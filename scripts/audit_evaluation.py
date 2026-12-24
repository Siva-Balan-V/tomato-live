"""Audit a token-free simulate_challenge.py run report against PostgreSQL.

Usage: DATABASE_URL=... python scripts/audit_evaluation.py run.json
Prints JSON. Exit 0: pass; 1: violations; 2: invalid input or database error.
Run after the simulator finishes. The audit reads one consistent snapshot.
"""

import argparse
import json
import os
from pathlib import Path
import sys
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


AUDIT_SQL = """
WITH run_orders AS (
    SELECT * FROM jsonb_to_recordset(%(orders)s) AS input(
        sequence int, order_id uuid, customer_id uuid, restaurant_id uuid,
        menu_item_id uuid, payment_event_id text, status text, paid boolean,
        rider_id uuid, offer_id uuid, assignment_id uuid
    )
), run_riders AS (
    SELECT * FROM jsonb_to_recordset(%(riders)s) AS input(rider_id uuid, user_id uuid, capacity int)
), scoped_orders AS (
    SELECT r.*, o.id AS db_id, o.customer_id AS db_customer_id, o.restaurant_id AS db_restaurant_id,
           o.status AS db_status, o.payment_status, o.ready_at, o.picked_up_at, o.delivered_at,
           j.id AS job_id, j.status AS job_status, p.id AS payment_id, rs.owner_id
    FROM run_orders r
    LEFT JOIN orders o ON o.id = r.order_id
    LEFT JOIN restaurants rs ON rs.id = o.restaurant_id
    LEFT JOIN dispatch_jobs j ON j.order_id = o.id
    LEFT JOIN payments p ON p.order_id = o.id AND p.status = 'SUCCEEDED'
        AND p.provider = 'mock' AND p.amount = o.total AND p.currency = o.currency
        AND p.paid_at IS NOT NULL AND p.provider_event_id = r.payment_event_id
), scoped_assignments AS (
    SELECT a.* FROM scoped_orders o JOIN order_assignments a ON a.order_id = o.db_id
), outbox_targets AS (
    SELECT db_id AS order_id, job_id AS aggregate_id, 'dispatch_jobs' AS aggregate_type
    FROM scoped_orders WHERE job_id IS NOT NULL
    UNION ALL
    SELECT o.db_id, f.id, 'rider_offers'
    FROM scoped_orders o JOIN rider_offers f ON f.dispatch_id = o.job_id
), invalid_outbox AS (
    -- Always check the metadata of retained rows, including older runs.
    SELECT t.order_id FROM outbox_targets t JOIN outbox_events e ON e.aggregate_id = t.aggregate_id
    WHERE e.aggregate_type <> t.aggregate_type
       OR (e.event_type = 'OFFER_EXPIRATION_REQUESTED') <> (t.aggregate_type = 'rider_offers')
       OR e.payload->'args' IS DISTINCT FROM jsonb_build_array(e.aggregate_id::text)
       OR (e.status = 'PUBLISHED') <> (e.published_at IS NOT NULL)
       OR (e.status = 'CLAIMED') <> (e.claim_token IS NOT NULL)
       OR (e.status = 'CLAIMED') <> (e.lease_expires_at IS NOT NULL)
), occupancy_edges AS (
    SELECT rider_id, assigned_at AS ts, 1 AS change FROM scoped_assignments
    UNION ALL
    SELECT rider_id, COALESCE(completed_at, released_at), -1 FROM scoped_assignments
    WHERE COALESCE(completed_at, released_at) IS NOT NULL
), occupancy AS (
    -- An assignment occupies [assigned_at, release); combine tied edges first.
    SELECT rider_id, SUM(SUM(change)) OVER (PARTITION BY rider_id ORDER BY ts) AS occupied
    FROM occupancy_edges GROUP BY rider_id, ts
), order_checks AS (
    SELECT o.sequence, o.order_id, check_result.invariant
    FROM scoped_orders o
    CROSS JOIN LATERAL (VALUES
        ('order_exists', o.db_id IS NOT NULL),
        ('order_identity', o.db_id IS NULL OR (
            o.db_customer_id = o.customer_id AND o.db_restaurant_id = o.restaurant_id
            AND EXISTS (SELECT 1 FROM order_items i WHERE i.order_id = o.db_id
                        AND i.menu_item_id = o.menu_item_id)
            AND EXISTS (SELECT 1 FROM order_idempotency_keys k WHERE k.order_id = o.db_id
                        AND k.customer_id = o.customer_id AND k.operation = 'create_order'
                        AND k.key = 'challenge-' || %(run_key)s || '-' || o.sequence)
        )),
        ('delivered', o.status = 'DELIVERED' AND o.db_status = 'DELIVERED'),
        ('payment', o.db_id IS NULL OR (NOT o.paid AND o.db_status <> 'DELIVERED'
         AND o.payment_status <> 'SUCCEEDED') OR (
            o.paid AND o.payment_status = 'SUCCEEDED' AND o.payment_id IS NOT NULL
            AND EXISTS (SELECT 1 FROM payment_webhook_events e WHERE e.order_id = o.db_id
                        AND e.payment_id = o.payment_id AND e.provider = 'mock'
                        AND e.provider_event_id = o.payment_event_id
                        AND e.event_type = 'payment.succeeded' AND e.processing_status = 'processed'
                        AND e.processed_at IS NOT NULL)
        )),
        ('delivered_status_history', o.db_status IS DISTINCT FROM 'DELIVERED' OR (
            SELECT array_agg(format('%%s>%%s', h.previous_status, h.new_status) ORDER BY h.created_at, h.id)
                   = ARRAY['>PLACED','PLACED>ACCEPTED','ACCEPTED>READY','READY>PICKED_UP','PICKED_UP>DELIVERED']
               AND bool_and(h.changed_by_user_id IS NOT DISTINCT FROM CASE h.new_status
                   WHEN 'PLACED' THEN o.customer_id WHEN 'ACCEPTED' THEN o.owner_id
                   WHEN 'READY' THEN o.owner_id ELSE (SELECT user_id FROM run_riders WHERE rider_id = o.rider_id)
               END)
            FROM order_status_history h WHERE h.order_id = o.db_id
        )),
        ('delivered_assignment', o.db_status IS DISTINCT FROM 'DELIVERED' OR (
            o.job_status = 'ASSIGNED' AND EXISTS (
                SELECT 1 FROM scoped_assignments a JOIN rider_offers f ON f.id = a.offer_id
                WHERE a.order_id = o.db_id AND a.id = o.assignment_id AND a.offer_id = o.offer_id
                  AND a.rider_id = o.rider_id AND a.status = 'COMPLETED' AND f.dispatch_id = o.job_id
                  AND f.status = 'ACCEPTED' AND f.accepted_at = a.assigned_at
                  AND o.ready_at <= f.offered_at AND f.offered_at <= f.accepted_at
                  AND a.assigned_at < f.expires_at AND a.assigned_at <= a.picked_up_at
                  AND a.picked_up_at = o.picked_up_at AND a.picked_up_at <= a.completed_at
                  AND a.completed_at = o.delivered_at
            )
        )),
        ('current_assignments', (SELECT count(*) FROM scoped_assignments a
            WHERE a.order_id = o.db_id AND a.status IN ('ACTIVE','PICKED_UP')) <=
            CASE WHEN o.db_status IN ('DELIVERED','CANCELLED') THEN 0 ELSE 1 END),
        ('outbox_metadata', NOT EXISTS (SELECT 1 FROM invalid_outbox e WHERE e.order_id = o.db_id)),
        ('fresh_dispatch_outbox', o.ready_at IS NULL OR o.ready_at <= now() - interval '7 days' OR EXISTS (
            SELECT 1 FROM outbox_events e WHERE e.aggregate_id = o.job_id
              AND e.aggregate_type = 'dispatch_jobs' AND e.event_type = 'DISPATCH_REQUESTED'
        )),
        ('fresh_offer_outbox', NOT EXISTS (
            SELECT 1 FROM rider_offers f WHERE f.dispatch_id = o.job_id
              AND f.offered_at > now() - interval '7 days' AND NOT EXISTS (
                  SELECT 1 FROM outbox_events e WHERE e.aggregate_id = f.id
                    AND e.aggregate_type = 'rider_offers' AND e.event_type = 'OFFER_EXPIRATION_REQUESTED'
              )
        )),
        ('offer_lifecycle', NOT EXISTS (
            SELECT 1 FROM rider_offers f LEFT JOIN scoped_assignments a ON a.offer_id = f.id
            WHERE (f.order_id = o.db_id OR f.dispatch_id = o.job_id) AND (
                f.order_id IS DISTINCT FROM o.db_id OR f.dispatch_id IS DISTINCT FROM o.job_id
                OR (f.status = 'PENDING' AND o.job_status IS DISTINCT FROM 'OFFERED')
                OR (f.status = 'ACCEPTED' AND (
                    a.id IS NULL OR a.order_id <> f.order_id OR a.rider_id <> f.rider_id
                    OR f.accepted_at IS DISTINCT FROM f.resolved_at OR f.accepted_at IS NULL
                    OR f.accepted_at >= f.expires_at OR f.accepted_at < f.offered_at
                )) OR (f.status <> 'ACCEPTED' AND a.id IS NOT NULL)
            )
        ))
    ) AS check_result(invariant, passed)
    WHERE passed IS NOT TRUE
)
SELECT invariant, sequence, order_id, NULL::uuid AS rider_id FROM order_checks
UNION ALL
SELECT check_result.invariant, NULL, NULL, r.rider_id
FROM run_riders r LEFT JOIN riders d ON d.id = r.rider_id
CROSS JOIN LATERAL (VALUES
    ('rider_identity', d.user_id = r.user_id),
    ('run_peak_capacity', NOT EXISTS (SELECT 1 FROM occupancy p
                                      WHERE p.rider_id = r.rider_id AND p.occupied > r.capacity)),
    ('current_capacity', (SELECT count(*) FROM order_assignments a
                          WHERE a.rider_id = r.rider_id AND a.status IN ('ACTIVE','PICKED_UP'))
                         <= d.max_capacity)
) AS check_result(invariant, passed)
WHERE passed IS NOT TRUE
ORDER BY invariant, sequence, rider_id
"""


def report_parameters(report):
    run_key = report["run_id"]
    if UUID(run_key).hex != run_key:
        raise ValueError("invalid run ID")
    orders, riders = report["orders"], report["riders"]
    if not (1 <= len(orders) == report["config"]["orders"] <= 10_000
            and 1 <= len(riders) == report["config"]["riders"] <= 10_000):
        raise ValueError("incomplete report")
    rider_ids = set()
    for row in riders:
        rider_id = UUID(row["rider_id"])
        UUID(row["user_id"])
        if rider_id in rider_ids or type(row["capacity"]) is not int or not 1 <= row["capacity"] <= 20:
            raise ValueError("invalid rider")
        rider_ids.add(rider_id)
    order_ids, sequences = set(), set()
    for row in orders:
        seq = row["sequence"]
        if type(seq) is not int or not 1 <= seq <= len(orders) or seq in sequences:
            raise ValueError("invalid order sequence")
        sequences.add(seq)
        for field in ("customer_id", "restaurant_id", "menu_item_id"):
            UUID(row[field])
        for field in ("order_id", "rider_id", "offer_id", "assignment_id"):
            if row[field] is not None:
                identifier = UUID(row[field])
                if field == "order_id":
                    if identifier in order_ids:
                        raise ValueError("duplicate order")
                    order_ids.add(identifier)
                if field == "rider_id" and identifier not in rider_ids:
                    raise ValueError("rider outside run")
        if (type(row["paid"]) is not bool or not isinstance(row["status"], str)
                or row["payment_event_id"] not in (None, f"evt_challenge_{run_key}_{seq}")):
            raise ValueError("invalid order outcome")
    return {"run_key": run_key, "orders": Jsonb(orders), "riders": Jsonb(riders)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("report", type=Path, help="Simulator run --output-json file (not the actor manifest)")
    args = parser.parse_args(argv)
    try:
        parameters = report_parameters(json.loads(args.report.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        parser.error("invalid or incomplete simulator run report")
    dsn = os.getenv("DATABASE_URL")
    if not dsn:
        parser.error("DATABASE_URL must point at the PostgreSQL database used for the run")
    try:
        with psycopg.connect(dsn.replace("postgresql+psycopg://", "postgresql://", 1),
                             connect_timeout=5, row_factory=dict_row) as db:
            db.read_only = True
            db.execute("SET LOCAL statement_timeout = '30s'")
            violations = db.execute(AUDIT_SQL, parameters).fetchall()
    except psycopg.Error as exc:
        # Do not print DSNs or credentials from server/client exception messages.
        print(f"Audit database error: {type(exc).__name__}", file=sys.stderr)
        return 2
    print(json.dumps({"run_id": parameters["run_key"], "passed": not violations,
                      "violation_count": len(violations), "violations": violations}, default=str, indent=2))
    return int(bool(violations))


if __name__ == "__main__":
    sys.exit(main())
