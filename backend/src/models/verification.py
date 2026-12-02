"""SQL access for board identity, editions, score ledger, incidents, rechecks."""
from uuid import uuid4

from psycopg.types.json import Jsonb


# ---------------------------------------------------------------------------
# Label changes (换签记录)
# ---------------------------------------------------------------------------

def insert_label_change(conn, *, label, original_board, dataset_id, changed_at, actor_id, note):
    row = conn.execute(
        """INSERT INTO label_changes
               (id, label, original_board, dataset_id, changed_at, actor_id, note)
           VALUES (%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT DO NOTHING
           RETURNING *""",
        (uuid4(), label, original_board, dataset_id, changed_at, actor_id, note),
    ).fetchone()
    if row is not None:
        return row, True
    return conn.execute(
        """SELECT * FROM label_changes
           WHERE label=%s AND original_board=%s
             AND COALESCE(dataset_id, '00000000-0000-0000-0000-000000000000'::uuid)
                 = COALESCE(%s, '00000000-0000-0000-0000-000000000000'::uuid)
           ORDER BY created_at DESC, id DESC LIMIT 1""",
        (label, original_board, dataset_id),
    ).fetchone(), False


def get_label_change(conn, change_id):
    return conn.execute("SELECT * FROM label_changes WHERE id=%s", (change_id,)).fetchone()


def list_label_changes(conn, label=None, original_board=None, limit=30, offset=0):
    clauses = []
    args = []
    if label:
        clauses.append("label=%s")
        args.append(label)
    if original_board:
        clauses.append("original_board=%s")
        args.append(original_board)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return conn.execute(
        f"SELECT * FROM label_changes{where} ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
        (*args, limit, offset),
    ).fetchall()


def all_label_changes(conn):
    return conn.execute(
        "SELECT * FROM label_changes ORDER BY created_at, id"
    ).fetchall()


# ---------------------------------------------------------------------------
# Verification editions (验版) and frozen fits
# ---------------------------------------------------------------------------

def insert_edition(conn, *, code, dataset_id, run_id, created_by, parameters):
    return conn.execute(
        """INSERT INTO verification_editions
               (id, code, dataset_id, run_id, created_by, parameters)
           VALUES (%s,%s,%s,%s,%s,%s) RETURNING *""",
        (uuid4(), code, dataset_id, run_id, created_by, Jsonb(parameters)),
    ).fetchone()


def get_edition(conn, edition_id, lock=False):
    statement = "SELECT * FROM verification_editions WHERE id=%s FOR UPDATE" if lock else \
                "SELECT * FROM verification_editions WHERE id=%s"
    return conn.execute(statement, (edition_id,)).fetchone()


def get_edition_by_code(conn, code):
    return conn.execute("SELECT * FROM verification_editions WHERE code=%s", (code,)).fetchone()


def list_editions(conn, status=None, dataset_id=None, limit=30, offset=0):
    clauses = []
    args = []
    if status:
        clauses.append("status=%s")
        args.append(status)
    if dataset_id:
        clauses.append("dataset_id=%s")
        args.append(dataset_id)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return conn.execute(
        f"""SELECT e.*, u.username AS creator
            FROM verification_editions e LEFT JOIN users u ON u.id=e.created_by
            {where}
            ORDER BY e.created_at DESC, e.id DESC LIMIT %s OFFSET %s""",
        (*args, limit, offset),
    ).fetchall()


def suspend_edition(conn, edition_id, reason, incident_id):
    return conn.execute(
        """UPDATE verification_editions
           SET status='suspended', suspend_reason=%s, open_incident_id=%s,
               suspended_at=now(), updated_at=now()
           WHERE id=%s AND status <> 'suspended' RETURNING *""",
        (reason, incident_id, edition_id),
    ).fetchone()


def restore_edition(conn, edition_id):
    return conn.execute(
        """UPDATE verification_editions
           SET status='restored', open_incident_id=NULL, restored_at=now(), updated_at=now()
           WHERE id=%s RETURNING *""",
        (edition_id,),
    ).fetchone()


def editions_for_run(conn, run_id):
    return conn.execute(
        "SELECT * FROM verification_editions WHERE run_id=%s ORDER BY created_at, id",
        (run_id,),
    ).fetchall()


def insert_fit(conn, *, edition_id, cluster_count, bundle, created_by):
    return conn.execute(
        """INSERT INTO edition_fits
               (id, edition_id, cluster_count, fields, seed, scaler_mean, scaler_scale,
                centroids_scaled, centroids_original, profiles, cutoff,
                fit_boards, fit_labels, fit_row_ids, created_by)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
        (
            uuid4(), edition_id, cluster_count, Jsonb(bundle["fields"]), bundle["seed"],
            Jsonb(bundle["scaler_mean"]), Jsonb(bundle["scaler_scale"]),
            Jsonb(bundle["centroids_scaled"]), Jsonb(bundle["centroids_original"]),
            Jsonb(bundle["profiles"]), bundle["cutoff"],
            Jsonb(bundle["fit_boards"]), Jsonb(bundle["fit_labels"]),
            Jsonb(bundle["fit_row_ids"]), created_by,
        ),
    ).fetchone()


def get_fit_by_edition(conn, edition_id):
    return conn.execute(
        "SELECT * FROM edition_fits WHERE edition_id=%s", (edition_id,)
    ).fetchone()


def all_fits(conn):
    return conn.execute("SELECT * FROM edition_fits ORDER BY created_at, id").fetchall()


def get_fit(conn, fit_id):
    return conn.execute("SELECT * FROM edition_fits WHERE id=%s", (fit_id,)).fetchone()


# ---------------------------------------------------------------------------
# Board score ledger (每次评分用的板)
# ---------------------------------------------------------------------------

def insert_board_score(conn, *, edition_id, fit_id, dataset_id, round_name,
                        physical_board, board_label, board_labels, label_change_id,
                        actor_id, records, metrics):
    return conn.execute(
        """INSERT INTO board_scores
               (id, edition_id, fit_id, dataset_id, round, physical_board, board_label,
                board_labels, label_change_id, actor_id, microzone_count, metrics, records)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
        (
            uuid4(), edition_id, fit_id, dataset_id, round_name, physical_board, board_label,
            Jsonb(board_labels), label_change_id, actor_id, len(records),
            Jsonb(metrics), Jsonb(records),
        ),
    ).fetchone()


def get_board_score(conn, score_id):
    return conn.execute(
        """SELECT s.*, e.code AS edition_code, u.username AS actor_name
           FROM board_scores s
           JOIN verification_editions e ON e.id=s.edition_id
           LEFT JOIN users u ON u.id=s.actor_id
           WHERE s.id=%s""",
        (score_id,),
    ).fetchone()


def get_board_score_by_physical(conn, physical_board):
    return conn.execute(
        """SELECT s.*, e.code AS edition_code, u.username AS actor_name
           FROM board_scores s
           JOIN verification_editions e ON e.id=s.edition_id
           LEFT JOIN users u ON u.id=s.actor_id
           WHERE s.physical_board=%s""",
        (physical_board,),
    ).fetchone()


def list_board_scores(conn, edition_id=None, physical_board=None, board_label=None,
                      round_name=None, limit=30, offset=0):
    clauses = []
    args = []
    if edition_id:
        clauses.append("s.edition_id=%s")
        args.append(edition_id)
    if physical_board:
        clauses.append("s.physical_board=%s")
        args.append(physical_board)
    if board_label:
        clauses.append("s.board_label=%s")
        args.append(board_label)
    if round_name:
        clauses.append("s.round=%s")
        args.append(round_name)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    return conn.execute(
        f"""SELECT s.*, e.code AS edition_code, u.username AS actor_name
            FROM board_scores s
            JOIN verification_editions e ON e.id=s.edition_id
            LEFT JOIN users u ON u.id=s.actor_id
            {where}
            ORDER BY s.created_at DESC, s.id DESC LIMIT %s OFFSET %s""",
        (*args, limit, offset),
    ).fetchall()


def all_board_scores(conn):
    return conn.execute(
        """SELECT s.*, e.code AS edition_code
           FROM board_scores s JOIN verification_editions e ON e.id=s.edition_id
           ORDER BY s.created_at, s.id"""
    ).fetchall()


# ---------------------------------------------------------------------------
# Incidents (违规留档)
# ---------------------------------------------------------------------------

def insert_incident(conn, *, kind, dedupe_key, primary_edition_id,
                    counterpart_edition_id, physical_board, label, evidence):
    return conn.execute(
        """INSERT INTO verification_incidents
               (id, kind, dedupe_key, primary_edition_id, counterpart_edition_id,
                physical_board, label, evidence)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (dedupe_key) DO NOTHING RETURNING *""",
        (uuid4(), kind, dedupe_key, primary_edition_id, counterpart_edition_id,
         physical_board, label, Jsonb(evidence)),
    ).fetchone()


def get_incident(conn, incident_id):
    return conn.execute(
        """SELECT i.*, e.code AS primary_edition_code, c.code AS counterpart_edition_code
           FROM verification_incidents i
           LEFT JOIN verification_editions e ON e.id=i.primary_edition_id
           LEFT JOIN verification_editions c ON c.id=i.counterpart_edition_id
           WHERE i.id=%s""",
        (incident_id,),
    ).fetchone()


def list_incidents(conn, status=None, limit=30, offset=0):
    if status:
        return conn.execute(
            """SELECT i.*, e.code AS primary_edition_code, c.code AS counterpart_edition_code
               FROM verification_incidents i
               LEFT JOIN verification_editions e ON e.id=i.primary_edition_id
               LEFT JOIN verification_editions c ON c.id=i.counterpart_edition_id
               WHERE i.status=%s ORDER BY i.detected_at DESC, i.id DESC LIMIT %s OFFSET %s""",
            (status, limit, offset),
        ).fetchall()
    return conn.execute(
        """SELECT i.*, e.code AS primary_edition_code, c.code AS counterpart_edition_code
           FROM verification_incidents i
           LEFT JOIN verification_editions e ON e.id=i.primary_edition_id
           LEFT JOIN verification_editions c ON c.id=i.counterpart_edition_id
           ORDER BY i.detected_at DESC, i.id DESC LIMIT %s OFFSET %s""",
        (limit, offset),
    ).fetchall()


def resolve_open_incidents_for_edition(conn, edition_id, note):
    return conn.execute(
        """UPDATE verification_incidents
           SET status='resolved', resolved_at=now(), resolution_note=%s
           WHERE primary_edition_id=%s AND status='open' RETURNING id""",
        (note, edition_id),
    ).fetchall()


# ---------------------------------------------------------------------------
# Re-verification orders and re-signatures (复验与重签)
# ---------------------------------------------------------------------------

def insert_reverification(conn, *, edition_id, fit_id, actor_id, board_score_ids,
                          physical_boards, metrics, gate):
    return conn.execute(
        """INSERT INTO reverifications
               (id, edition_id, fit_id, actor_id, board_score_ids, physical_boards,
                metrics, gate)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
        (uuid4(), edition_id, fit_id, actor_id, Jsonb(board_score_ids),
         Jsonb(physical_boards), Jsonb(metrics), Jsonb(gate)),
    ).fetchone()


def get_reverification(conn, recheck_id, lock=False):
    statement = "SELECT * FROM reverifications WHERE id=%s FOR UPDATE" if lock else \
                "SELECT * FROM reverifications WHERE id=%s"
    return conn.execute(statement, (recheck_id,)).fetchone()


def list_reverifications(conn, edition_id):
    return conn.execute(
        """SELECT r.*, u.username AS actor_name, s.username AS signer_name
           FROM reverifications r
           LEFT JOIN users u ON u.id=r.actor_id
           LEFT JOIN users s ON s.id=r.signer_id
           WHERE r.edition_id=%s ORDER BY r.created_at DESC, r.id DESC""",
        (edition_id,),
    ).fetchall()


def sign_reverification(conn, recheck_id, signer_id, verdict, note):
    return conn.execute(
        """UPDATE reverifications
           SET status=%s, signer_id=%s, verdict=%s, note=%s, signed_at=now()
           WHERE id=%s AND status='awaiting_signature' RETURNING *""",
        ("approved" if verdict == "approve" else "rejected", signer_id, verdict, note, recheck_id),
    ).fetchone()
