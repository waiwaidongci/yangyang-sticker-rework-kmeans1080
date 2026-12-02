"""Physical-board identity and board-disjoint blind verification.

The wayfinding signs are renumbered.  Observation rows carry the current sign
number in ``board``; a :class:`label change` record maps that label back to the
stable physical board (``original_board``).  Every fit / blind split and every
score is therefore keyed by the physical board, never by the displayed number.

The original fit persists scaler mean/scale and ordered centroids.  Re-verification
scores new boards with that frozen bundle only — it never refits.
"""
from collections import defaultdict
from datetime import datetime
from uuid import UUID

import numpy as np
from sklearn.cluster import KMeans
from sklearn.metrics import silhouette_score
from sklearn.preprocessing import StandardScaler

from src.domain.algorithm import FIELDS, SEED
from src.domain.decision import RULE as GATE_RULE
from src.domain.numeric import matrix, number

DEFAULT_GATE_THRESHOLD = GATE_RULE["threshold"]  # 0.46, same acceptance bar as the run handoff


# ---------------------------------------------------------------------------
# Identity resolution
# ---------------------------------------------------------------------------

def _time_key(value):
    """Orderable key for timestamps that may arrive as datetime or ISO text."""
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return datetime.min
    return datetime.min


def change_order_key(change):
    return (_time_key(change.get("created_at")), str(change.get("id") or ""))


def latest_mapping(changes):
    """Effective ``label -> original_board`` map: the latest arrived record wins."""
    mapping = {}
    for change in sorted(changes, key=change_order_key):
        mapping[change["label"]] = change["original_board"]
    return mapping


def resolve_label(label, mapping):
    """Resolve a row's current sign label to its physical board identity."""
    return mapping.get(label, label)


def group_rows_by_physical(rows, mapping):
    """Group observation rows by resolved physical board.

    Returns an ordered dict ``physical_board -> {"labels": set[str], "rows": [...]}``
    ordered by first appearance of the physical board in the input.
    """
    groups = {}
    order = []
    for row in rows:
        physical = resolve_label(row["board"], mapping)
        if physical not in groups:
            groups[physical] = {"labels": set(), "rows": []}
            order.append(physical)
        groups[physical]["labels"].add(row["board"])
        groups[physical]["rows"].append(row)
    return {physical: groups[physical] for physical in order}


def resolve_token(token, rows, mapping, changes):
    """Resolve a request-supplied board token to ``(physical, target_labels)``.

    A token is either a current sign label present in the observation rows or an
    original physical-board id appearing in the change records.  ``target_labels``
    is ``None`` when the whole physical board (all aliases) must be scored.
    """
    row_labels = {row["board"] for row in rows}
    original_ids = {change["original_board"] for change in changes}
    mapped_labels = {change["label"]: change["original_board"] for change in changes}

    if token in row_labels:
        return resolve_label(token, mapping), [token]
    if token in original_ids or token in mapping.values():
        aliases = sorted({
            label for label, original in mapped_labels.items() if original == token
        })
        return token, aliases or None
    # A mapped label that is not present in this batch is still resolvable.
    if token in mapped_labels:
        return mapped_labels[token], [token]
    raise ValueError(f"Unknown board '{token}': it is neither a batch label nor a known original board.")


def select_fit_boards(rows, mapping, requested=None):
    """Choose the physical boards that participate in the fit.

    Explicit ``requested`` tokens are resolved and validated against the batch.
    Without an explicit list a deterministic even-index split gives roughly half
    the physical boards to fitting and leaves the rest as the blind pool.
    """
    groups = group_rows_by_physical(rows, mapping)
    physicals = list(groups)
    if requested:
        chosen = []
        for token in requested:
            if token in groups:  # already a canonical physical board
                chosen.append(token)
            elif token in mapping.values():  # an original board id from a change record
                chosen.append(token)
            elif token in mapping:  # a current sign label with a change mapping
                chosen.append(mapping[token])
            else:
                raise ValueError(f"Unknown fit board '{token}'.")
        if len(set(chosen)) != len(chosen):
            raise ValueError("fit_boards must not contain the same physical board twice.")
        missing = [physical for physical in chosen if physical not in groups]
        if missing:
            raise ValueError(f"Fit boards have no observations in this batch: {', '.join(missing)}.")
        return chosen
    return [physical for index, physical in enumerate(physicals) if index % 2 == 0]


def eligible_boards(rows, mapping, fit_boards, scored_physicals):
    """Classify every physical board as ``fit`` / ``scored`` / ``available``."""
    fit_set = set(fit_boards)
    scored_set = set(scored_physicals)
    result = []
    for physical, group in group_rows_by_physical(rows, mapping).items():
        if physical in fit_set:
            status = "fit"
        elif physical in scored_set:
            status = "scored"
        else:
            status = "available"
        result.append({
            "physical_board": physical,
            "labels": sorted(group["labels"]),
            "microzone_count": len(group["rows"]),
            "status": status,
        })
    return result


def build_identity_graph(changes, scores=()):
    """Union-find over sign labels, original-board ids and score identities.

    A late label-change record can connect two previously distinct score keys to
    the same physical board; the graph makes that equivalence visible to
    selection and reconciliation.
    """
    uf = _UnionFind()
    for change in changes:
        uf.union(("label", change["label"]), ("original", change["original_board"]))
    for score in scores:
        uf.union(("label", score["board_label"]), ("physical", score["physical_board"]))
    return uf


def candidate_board_statuses(rows, mapping, fit_boards, scores, changes):
    """Graph-aware eligibility for board selection / re-verification.

    A candidate group is ``scored`` when any of its labels or its resolved
    physical identity is equivalent (through all known label changes and score
    snapshots) to an existing score.  It is ``fit`` when its resolved identity
    matches the edition's frozen fit-board list.
    """
    uf = build_identity_graph(changes, scores)
    scored_roots = {uf.find(("physical", score["physical_board"])) for score in scores}
    fit_set = set(fit_boards)
    result = []
    for physical, group in group_rows_by_physical(rows, mapping).items():
        labels = sorted(group["labels"])
        roots = {uf.find(("physical", physical))} | {uf.find(("label", label)) for label in labels}
        if physical in fit_set or roots & {uf.find(("physical", token)) for token in fit_set}:
            status = "fit"
        elif physical in {score["physical_board"] for score in scores} or (roots & scored_roots):
            status = "scored"
        else:
            status = "available"
        result.append({
            "physical_board": physical,
            "labels": labels,
            "microzone_count": len(group["rows"]),
            "status": status,
        })
    return result


# ---------------------------------------------------------------------------
# Fitting with explicit physical-board separation and frozen scoring
# ---------------------------------------------------------------------------

def validate_locations(rows):
    locations = {(row["board"], row["position"]) for row in rows}
    if len(locations) != len(rows):
        raise ValueError("Each board position must have one measurement per batch.")


def fit_bundle(rows, cluster_count, fit_boards, mapping, seed=SEED):
    """Fit scaler + K-means on microzones of the fit physical boards only.

    The returned bundle is JSON-serializable and is the single source of truth
    for every later score (including re-verification).
    """
    validate_locations(rows)
    fit_set = set(fit_boards)
    fit_indices = [
        index for index, row in enumerate(rows)
        if resolve_label(row["board"], mapping) in fit_set
    ]
    if not fit_indices:
        raise ValueError("No observations belong to the selected fit boards.")

    values = matrix(rows, FIELDS)
    fit_values = values[fit_indices]
    if len(np.unique(fit_values, axis=0)) < cluster_count:
        raise ValueError("There are fewer distinct fitting measurements than residue profiles.")

    scaler = StandardScaler().fit(fit_values)
    features = scaler.transform(values)
    model = KMeans(n_clusters=cluster_count, n_init=15, random_state=seed).fit(features[fit_indices])

    centroids_original = scaler.inverse_transform(model.cluster_centers_)
    order = sorted(range(cluster_count), key=lambda index: tuple(centroids_original[index]))
    profiles = [f"R{i + 1}" for i in range(cluster_count)]
    ordered_scaled = model.cluster_centers_[order]
    ordered_original = centroids_original[order]

    all_distances = model.transform(features)[:, order]
    fit_nearest = all_distances[fit_indices].min(axis=1)
    cutoff = max(0.22, float(np.quantile(fit_nearest, 0.96)))

    fit_row_ids = [rows[index]["id"] for index in fit_indices]
    fit_labels = sorted({rows[index]["board"] for index in fit_indices})
    return {
        "cluster_count": cluster_count,
        "fields": list(FIELDS),
        "seed": seed,
        "scaler_mean": [float(value) for value in scaler.mean_],
        "scaler_scale": [float(value) for value in scaler.scale_],
        "centroids_scaled": ordered_scaled.tolist(),
        "centroids_original": [
            {"residue_profile": profile, **dict(zip(FIELDS, map(number, centroid)))}
            for profile, centroid in zip(profiles, ordered_original)
        ],
        "profiles": profiles,
        "cutoff": number(cutoff),
        "fit_boards": sorted(fit_set),
        "fit_labels": fit_labels,
        "fit_row_ids": fit_row_ids,
    }


def bundle_from_row(fit_row):
    """Reconstruct the in-memory bundle from a persisted ``edition_fits`` row."""
    return {
        "cluster_count": fit_row["cluster_count"],
        "fields": list(fit_row["fields"]),
        "seed": fit_row["seed"],
        "scaler_mean": list(fit_row["scaler_mean"]),
        "scaler_scale": list(fit_row["scaler_scale"]),
        "centroids_scaled": np.asarray(fit_row["centroids_scaled"], dtype=float),
        "profiles": list(fit_row["profiles"]),
        "cutoff": float(fit_row["cutoff"]),
    }


def score_rows(rows, bundle):
    """Score observations with a frozen centroid/scale bundle (no fitting)."""
    fields = bundle["fields"]
    values = matrix(rows, fields)
    mean = np.asarray(bundle["scaler_mean"], dtype=float)
    scale = np.asarray(bundle["scaler_scale"], dtype=float)
    centroids = np.asarray(bundle["centroids_scaled"], dtype=float)
    profiles = bundle["profiles"]
    cutoff = float(bundle["cutoff"])

    scaled = (values - mean) / scale
    distances = np.sqrt(((scaled[:, None, :] - centroids[None, :, :]) ** 2).sum(axis=2))
    assignments = distances.argmin(axis=1)
    nearest = distances.min(axis=1)
    if len(profiles) > 1:
        second = np.partition(distances, 1, axis=1)[:, 1]
    else:
        second = np.full(len(rows), np.inf)
    ambiguity = np.divide(nearest, second, out=np.zeros_like(nearest), where=second > 0)

    records = []
    for index, row in enumerate(rows):
        records.append({
            "id": row["id"],
            "board": row["board"],
            "position": row["position"],
            "residue_profile": profiles[assignments[index]],
            "residue_area_pct": row["residue_area_pct"],
            "speck_count": row.get("speck_count"),
            "cloth_drag_n": row["cloth_drag_n"],
            "centroid_distance": number(nearest[index]),
            "boundary_ratio": number(ambiguity[index]),
            "review": bool(nearest[index] > cutoff or ambiguity[index] >= 0.80),
        })
    metrics = {
        "microzones": len(rows),
        "mean_centroid_distance": number(float(nearest.mean())),
        "max_centroid_distance": number(float(nearest.max())),
        "review_count": int(sum(record["review"] for record in records)),
        "profile_counts": {
            profile: int(sum(1 for record in records if record["residue_profile"] == profile))
            for profile in profiles
        },
    }
    return records, metrics


def blind_gate(rows, bundle, threshold=DEFAULT_GATE_THRESHOLD):
    """Frozen-assignment silhouette on a blind/recheck board set."""
    if not rows:
        return {"metric": "blind_silhouette", "operator": ">=", "threshold": threshold,
                "observed": -1.0, "eligible": False}
    records, _metrics = score_rows(rows, bundle)
    fields = bundle["fields"]
    values = matrix(rows, fields)
    mean = np.asarray(bundle["scaler_mean"], dtype=float)
    scale = np.asarray(bundle["scaler_scale"], dtype=float)
    centroids = np.asarray(bundle["centroids_scaled"], dtype=float)
    scaled = (values - mean) / scale
    distances = np.sqrt(((scaled[:, None, :] - centroids[None, :, :]) ** 2).sum(axis=2))
    labels = distances.argmin(axis=1)
    distinct = len(np.unique(labels))
    observed = (
        float(silhouette_score(scaled, labels))
        if 1 < distinct < len(rows)
        else -1.0
    )
    observed = number(observed)
    return {
        "metric": "blind_silhouette", "operator": ">=", "threshold": threshold,
        "observed": observed, "eligible": observed >= threshold,
    }


# ---------------------------------------------------------------------------
# Late label-change reconciliation: reveal sample mixing / blind reuse
# ---------------------------------------------------------------------------

class _UnionFind:
    def __init__(self):
        self.parent = {}

    def find(self, token):
        self.parent.setdefault(token, token)
        root = token
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[token] != token:
            nxt = self.parent[token]
            self.parent[token] = root
            token = nxt
        return root

    def union(self, left, right):
        left_root = self.find(left)
        right_root = self.find(right)
        if left_root != right_root:
            self.parent[right_root] = left_root


def _score_time(score):
    return _time_key(score.get("created_at"))


def analyze_reconciliation(changes, scores, fits=()):
    """Compare all change records / fit lists against the score ledger.

    Returns deterministic finding dicts.  Findings are later persisted with
    dedupe keys; this function is pure so the rule can be unit-tested.

    Finding kinds:
    - ``blind_reuse``: one physical board (identity graph) has >=2 scores;
      the latest scoring edition is the party that reused the board.
    - ``sample_mixing``: one sign label is claimed by several original boards
      (contradictory relabelling), or an edition's fit boards and blind boards
      turn out to be the same physical board after late records.
    """
    findings = []
    uf = build_identity_graph(changes, scores)

    scores_by_root = defaultdict(list)
    for score in scores:
        scores_by_root[uf.find(("physical", score["physical_board"]))].append(score)

    # 1) Blind reuse: the accumulated identity graph puts >=2 scored events on one
    #    physical board.  The later score is the party that reused the board.
    for root, component_scores in scores_by_root.items():
        if len(component_scores) < 2:
            continue
        ordered = sorted(component_scores, key=lambda s: (_score_time(s), str(s["id"])))
        first, last = ordered[0], ordered[-1]
        component_changes = [
            change for change in changes
            if uf.find(("label", change["label"])) == root
            or uf.find(("original", change["original_board"])) == root
        ]
        original_ids = sorted({c["original_board"] for c in component_changes})
        canonical = original_ids[0] if len(original_ids) == 1 else last["physical_board"]
        score_ids = [str(score["id"]) for score in ordered]
        change_ids = [str(change["id"]) for change in component_changes]
        findings.append({
            "kind": "blind_reuse",
            "dedupe_key": "reuse:" + ":".join(score_ids),
            "physical_board": canonical,
            "label": last["board_label"],
            "primary_edition_id": last["edition_id"],
            "counterpart_edition_id": first["edition_id"],
            "evidence": {
                "reason": "Multiple scored events resolve to the same physical board after label changes.",
                "score_ids": score_ids,
                "change_ids": change_ids,
                "earliest_score_id": str(first["id"]),
                "latest_score_id": str(last["id"]),
                "original_boards": original_ids,
                "labels": sorted({s["board_label"] for s in ordered}),
            },
            "detail": (
                f"Physical board {canonical} was scored {len(ordered)} times; "
                f"edition {last['edition_id']} produced the later score and must switch boards."
            ),
        })

    # 2) Sample mixing via contradictory换签: one current number maps to several
    #    original boards, so measurements under that label cannot be one board.
    changes_by_label = defaultdict(list)
    for change in changes:
        changes_by_label[change["label"]].append(change)

    for label, label_changes in changes_by_label.items():
        distinct_originals = sorted({c["original_board"] for c in label_changes})
        label_scores = [score for score in scores if score["board_label"] == label]
        if len(distinct_originals) <= 1 or not label_scores:
            continue
        for score in label_scores:
            findings.append({
                "kind": "sample_mixing",
                "dedupe_key": f"mix-conflict:{label}:{str(score['id'])}:{','.join(distinct_originals)}",
                "physical_board": score["physical_board"],
                "label": label,
                "primary_edition_id": score["edition_id"],
                "counterpart_edition_id": None,
                "evidence": {
                    "reason": "Conflicting label-change records map one sign number to multiple original boards.",
                    "label": label,
                    "original_boards": distinct_originals,
                    "score_ids": [str(score["id"])],
                    "change_ids": [str(c["id"]) for c in label_changes],
                },
                "detail": f"Label {label} maps to multiple original boards {distinct_originals}; edition {score['edition_id']} has mixed samples.",
            })

    # 3) Sample mixing via retrospective fit/blind collision inside one edition:
    #    the frozen fit board list and the edition's scored boards are the same
    #    physical board once late换签 identities are applied.
    scores_by_edition = defaultdict(list)
    for score in scores:
        scores_by_edition[score["edition_id"]].append(score)
    for fit in fits:
        edition_id = fit["edition_id"]
        edition_scores = scores_by_edition.get(edition_id, [])
        if not edition_scores:
            continue
        fit_roots = {uf.find(("physical", token)) for token in (fit.get("fit_boards") or [])}
        fit_roots |= {uf.find(("label", token)) for token in (fit.get("fit_labels") or [])}
        for score in edition_scores:
            score_root = uf.find(("physical", score["physical_board"]))
            label_root = uf.find(("label", score["board_label"]))
            if score_root in fit_roots or label_root in fit_roots:
                findings.append({
                    "kind": "sample_mixing",
                    "dedupe_key": f"mix-fit-collision:{str(edition_id)}:{str(score['id'])}",
                    "physical_board": score["physical_board"],
                    "label": score["board_label"],
                    "primary_edition_id": edition_id,
                    "counterpart_edition_id": None,
                    "evidence": {
                        "reason": "A scored blind board is the same physical board as a board used in this edition's fit.",
                        "edition_id": str(edition_id),
                        "fit_boards": fit.get("fit_boards"),
                        "score_id": str(score["id"]),
                        "score_physical_board": score["physical_board"],
                        "score_label": score["board_label"],
                    },
                    "detail": (
                        f"Edition {edition_id}'s fit and blind verification share physical board "
                        f"{score['physical_board']} after applying label changes."
                    ),
                })

    # Deduplicate identical findings (reconciliation may run repeatedly).
    unique = {}
    for finding in findings:
        unique.setdefault(finding["dedupe_key"], finding)
    return list(unique.values())


def board_token(value):
    """Normalize an id-ish value for logging/serialization."""
    if isinstance(value, UUID):
        return str(value)
    return value
