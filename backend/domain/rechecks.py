"""Assign the standard meter's two per-shift rechecks to the probes most likely at fault."""
from datetime import date

from pydantic import BaseModel

from core.errors import DomainError
from domain.assets import Ref, instrument, today

# Two probes on one sweep count as over tolerance when they disagree by more than this.
TOLERANCE_CM = .18
# Only near-equal heights compare the probes against each other rather than against the bath.
SAME_HEIGHT_CM = 2.0
# Virtual prior rechecks, split by the observed failure rate of every past recheck.
PRIOR_STRENGTH = 2.0
# A shift can consume the standard meter for at most this many probes.
SLOTS_PER_SHIFT = 2


class RecheckRequest(BaseModel):
    shift_date: date | None = None
    standard_serial: Ref | None = None


class RecheckResult(BaseModel):
    passed: bool


class LateRecheckResult(BaseModel):
    shift_date: date
    probe_serial: Ref
    standard_serial: Ref | None = None
    passed: bool


def failure_probability(own_failures, own_settled, all_failures, all_settled):
    """Posterior probability a probe has lost accuracy, from its own past rechecks only.

    A never-rechecked probe gets the pooled prior, so it can still be selected; the share
    of past rechecks that failed moves that prior when the pool itself is unusual.
    """
    rate = all_failures / all_settled if all_settled else .5
    alpha = PRIOR_STRENGTH * rate
    beta = PRIOR_STRENGTH * (1 - rate)
    return (own_failures + alpha) / (own_settled + alpha + beta)


def priority(probability, suspect_sweeps):
    """Expected over-tolerance sweeps for which a confirmed failure names the suspect."""
    return probability * suspect_sweeps


def order_candidates(candidates):
    """Candidates already carrying probability and sweep coverage, best first.

    The product is dominance-consistent: a probe ahead on both odds and reachable sweeps
    always lands first. Probability and count break the remaining ties deterministically.
    """
    return sorted(
        candidates,
        key=lambda row: (-row["priority"], -row["failure_probability"],
                         -row["unresolved_sweeps"], row["probe_serial"]),
    )


def over_tolerance_sweeps(conn):
    """Same-height sweeps whose calibrated pair disagrees beyond the recheck tolerance."""
    return conn.execute(
        """
        SELECT p.code, p.instrument_a, p.instrument_b, p.worst
        FROM (
            SELECT s.code, s.instrument_a, s.instrument_b,
                   max(abs((t.deviation_a+ca.correction)-(t.deviation_b+cb.correction))) AS worst
            FROM thermal_sweeps s
            JOIN thermal_ticks t ON t.sweep_code=s.code
            JOIN instrument_certificates ca ON ca.serial=s.instrument_a
            JOIN instrument_certificates cb ON cb.serial=s.instrument_b
            WHERE abs(s.height_a_cm-s.height_b_cm)<=%s
            GROUP BY s.code, s.instrument_a, s.instrument_b
        ) p
        WHERE p.worst>%s
        ORDER BY p.code
        """,
        (SAME_HEIGHT_CM, TOLERANCE_CM),
    ).fetchall()


def latest_status(conn):
    """Newest settled recheck outcome per probe; later passes retire an older failure."""
    rows = conn.execute(
        "SELECT DISTINCT ON (probe_serial) probe_serial, status FROM instrument_recheck_orders"
        " WHERE status<>'pending' ORDER BY probe_serial, id DESC"
    ).fetchall()
    return {row["probe_serial"]: row["status"] for row in rows}


def sweep_unresolved(sweep, statuses):
    """No probe on this sweep has been proven bad, and at least one is still unverified.

    A failed probe names the suspect for its own sweeps. Its never-rechecked partner is
    not treated as bad, but the sweep no longer needs a second suspect, so it drops out.
    """
    a, b = sweep["instrument_a"], sweep["instrument_b"]
    if statuses.get(a) == "failed" or statuses.get(b) == "failed":
        return False
    return not (statuses.get(a) == "passed" and statuses.get(b) == "passed")


def unresolved_sweeps(conn):
    """Over-tolerance sweeps that still lack a verified suspect probe."""
    statuses = latest_status(conn)
    return [row for row in over_tolerance_sweeps(conn) if sweep_unresolved(row, statuses)]


def coverage(serial, sweeps):
    return sum(1 for row in sweeps if serial in (row["instrument_a"], row["instrument_b"]))


def recheck_tally(conn, serial=None):
    where = " WHERE probe_serial=%s" if serial else ""
    params = (serial,) if serial else ()
    return conn.execute(
        "SELECT count(*) FILTER (WHERE status='failed') AS failures,"
        " count(*) FILTER (WHERE status<>'pending') AS settled"
        " FROM instrument_recheck_orders" + where, params
    ).fetchone()


def probability_for(conn, serial):
    own = recheck_tally(conn, serial)
    pooled = recheck_tally(conn)
    return failure_probability(own["failures"], own["settled"],
                               pooled["failures"], pooled["settled"])


def resolve_standard(conn, serial, moment, orders, *, must_exist=True):
    """Return the one standard meter that serves this shift, honouring prior assignments."""
    if serial is None:
        if orders:
            row = instrument(conn, orders[0]["standard_serial"])
        else:
            row = conn.execute(
                "SELECT * FROM instrument_certificates WHERE standard ORDER BY serial LIMIT 1"
            ).fetchone()
            if row is None:
                if must_exist:
                    raise DomainError(409, "No designated standard meter is registered")
                return None
    else:
        try:
            row = instrument(conn, serial)
        except DomainError:
            if must_exist:
                raise
            return None
        if not row["standard"] and conn.execute(
            "SELECT 1 FROM instrument_certificates WHERE standard LIMIT 1"
        ).fetchone():
            raise DomainError(409, "Only the designated standard meter may recheck probes")
    if row["valid_until"] < moment:
        raise DomainError(409, "Standard meter calibration expires before this shift")
    # One standard meter serves a shift; a later applicant may not quietly swap it.
    if orders and orders[0]["standard_serial"] != row["serial"]:
        raise DomainError(409, "This shift is already served by another standard meter")
    return row


def eligible_probes(conn, moment, standard_serial, statuses, orders):
    excluded = {standard_serial} | {row["probe_serial"] for row in orders}
    excluded |= {serial for serial, status in statuses.items() if status == "failed"}
    return [row["serial"] for row in conn.execute(
        "SELECT serial FROM instrument_certificates WHERE valid_until>=%s ORDER BY serial", (moment,)
    ) if row["serial"] not in excluded]


def rank_probes(eligible, sweeps, probabilities):
    """Rank probes already carrying their probability against the sweeps still open.

    Only an unresolved sweep can be explained by a new confirmed failure, so a probe
    that never took part in one has nothing to offer and sinks to the bottom.
    """
    candidates = [
        {
            "probe_serial": serial,
            "failure_probability": probabilities[serial],
            "unresolved_sweeps": coverage(serial, sweeps),
            "priority": priority(probabilities[serial], coverage(serial, sweeps)),
        }
        for serial in eligible
    ]
    return order_candidates(candidates)


def rank_candidates(conn, moment, standard_serial, orders=()):
    """Rank every probe eligible for a shift, never-rechecked probes included."""
    statuses = latest_status(conn)
    unresolved = unresolved_sweeps(conn)
    eligible = eligible_probes(conn, moment, standard_serial, statuses, orders)
    probabilities = {serial: probability_for(conn, serial) for serial in eligible}
    return rank_probes(eligible, unresolved, probabilities)


def shift_orders(conn, shift_date):
    return conn.execute(
        "SELECT * FROM instrument_recheck_orders WHERE shift_date=%s ORDER BY slot", (shift_date,)
    ).fetchall()


def next_slot(orders):
    """Pick the standard meter's next free slot for a shift.

    The meter cannot serve two probes at once, so a still-pending assignment blocks a
    second dispatch; the second probe is chosen only after the first result is in.
    Once both slots are used the shift is full.
    """
    if any(row["status"] == "pending" for row in orders):
        raise DomainError(409, "The standard meter is already dispatched for this shift")
    used = {row["slot"] for row in orders}
    free = [slot for slot in range(1, SLOTS_PER_SHIFT + 1) if slot not in used]
    if not free:
        raise DomainError(409, "Both recheck slots for this shift are already used")
    return free[0]


def allocate(conn, body, actor):
    moment = body.shift_date or today(conn)
    # Serialise every applicant for one shift so simultaneous claims dispatch to only one.
    conn.execute("SELECT pg_advisory_xact_lock(%s)", ((moment.toordinal() << 8) | 884302,))
    orders = shift_orders(conn, moment)
    slot = next_slot(orders)
    standard = resolve_standard(conn, body.standard_serial, moment, orders)
    # The second probe is chosen against whatever sweeps the first result left open.
    ranked = rank_candidates(conn, moment, standard["serial"], orders)
    if not ranked:
        raise DomainError(409, "No probe with a valid calibration is available for recheck")
    selected = ranked[0]
    return conn.execute(
        "INSERT INTO instrument_recheck_orders"
        "(shift_date, slot, probe_serial, standard_serial, requested_by, failure_probability,"
        " unresolved_sweeps, priority) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
        (moment, slot, selected["probe_serial"], standard["serial"], actor,
         selected["failure_probability"], selected["unresolved_sweeps"], selected["priority"]),
    ).fetchone()


def record_result(conn, order_id, body, actor, *, is_admin=False):
    order = conn.execute(
        "SELECT * FROM instrument_recheck_orders WHERE id=%s FOR UPDATE", (order_id,)
    ).fetchone()
    if order is None:
        raise DomainError(404, "Recheck assignment not found")
    if order["status"] != "pending":
        raise DomainError(409, "This recheck already has its result")
    if not is_admin and actor != order["requested_by"]:
        raise DomainError(409, "Only the technician holding the standard meter may report it")
    return _resolve(conn, order, body.passed, actor)


def record_late(conn, body, actor):
    """A result filed after the shift still belongs to the original shift and probe."""
    moment = body.shift_date
    conn.execute("SELECT pg_advisory_xact_lock(%s)", ((moment.toordinal() << 8) | 884302,))
    orders = shift_orders(conn, moment)
    existing = conn.execute(
        "SELECT * FROM instrument_recheck_orders WHERE shift_date=%s AND probe_serial=%s FOR UPDATE",
        (moment, body.probe_serial),
    ).fetchone()
    if existing:
        # The probe and shift on the assignment are authoritative, not the late filing.
        if body.standard_serial is not None and existing["standard_serial"] != body.standard_serial:
            raise DomainError(409, "Late result names a different standard meter than the assignment")
        if existing["status"] != "pending":
            if existing["status"] == ("passed" if body.passed else "failed"):
                return existing
            raise DomainError(409, "Late result contradicts the recorded outcome")
        return _resolve(conn, existing, body.passed, actor)
    standard = resolve_standard(conn, body.standard_serial, moment, orders)
    if body.probe_serial == standard["serial"]:
        raise DomainError(422, "The standard meter cannot recheck itself")
    free = next_slot(orders)
    probability = probability_for(conn, body.probe_serial)
    sweeps = coverage(body.probe_serial, unresolved_sweeps(conn))
    return conn.execute(
        "INSERT INTO instrument_recheck_orders"
        "(shift_date, slot, probe_serial, standard_serial, requested_by, status, failure_probability,"
        " unresolved_sweeps, priority, result_by, resolved_at)"
        " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now()) RETURNING *",
        (moment, free, body.probe_serial, standard["serial"], actor,
         "passed" if body.passed else "failed", probability, sweeps, priority(probability, sweeps), actor),
    ).fetchone()


def _resolve(conn, order, passed, actor):
    return conn.execute(
        "UPDATE instrument_recheck_orders SET status=%s, result_by=%s, resolved_at=now()"
        " WHERE id=%s RETURNING *",
        ("passed" if passed else "failed", actor, order["id"]),
    ).fetchone()
