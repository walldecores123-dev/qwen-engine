"""Coverage partitions for the study.

The window is partitioned into consecutive daily intervals; heavy scopes
split down to sub-day intervals when a source caps a page. Intervals are
half-open [start, end), boundaries are deduplicated, and work resumes from
the earliest uncovered interval. Unpageable results stay partial; the
uncovered intervals are exported, never silently dropped.
"""

DAY = 86400


def merge_ranges(ranges):
    out = []
    for a, b in sorted(ranges):
        if b <= a:
            continue
        if out and a <= out[-1][1]:
            out[-1][1] = max(b, out[-1][1])
        else:
            out.append([a, b])
    return [tuple(x) for x in out]


def gaps(start, end, ranges):
    cursor = start
    out = []
    for a, b in merge_ranges(ranges):
        if b <= cursor:
            continue
        if a >= end:
            break
        if a > cursor:
            out.append((cursor, min(a, end)))
        cursor = max(cursor, b)
    if cursor < end:
        out.append((cursor, end))
    return out


def daily_intervals(start, end):
    out = []
    cursor = int(start)
    end = int(end)
    while cursor < end:
        edge = min((cursor // DAY + 1) * DAY, end)
        out.append((cursor, edge))
        cursor = edge
    return out


def split_interval(a, b):
    mid = (int(a) + int(b)) // 2
    return (int(a), mid), (mid, int(b))


def earliest_uncovered(store, source, program, start, end,
                       done_states=("complete",)):
    rows = store.rows(
        "SELECT interval_start,interval_end,state FROM coverage "
        "WHERE source=? AND program=? AND interval_start>=? AND interval_end<=?",
        (source, program, int(start), int(end)))
    covered = [(r["interval_start"], r["interval_end"]) for r in rows
               if r["state"] in done_states]
    missing = gaps(int(start), int(end), covered)
    return missing[0] if missing else None


def uncovered_ranges(store, source, program, start, end,
                     done_states=("complete",)):
    rows = store.rows(
        "SELECT interval_start,interval_end,state FROM coverage "
        "WHERE source=? AND program=? AND interval_start>=? AND interval_end<=?",
        (source, program, int(start), int(end)))
    covered = [(r["interval_start"], r["interval_end"]) for r in rows
               if r["state"] in done_states]
    return gaps(int(start), int(end), covered)


def coverage_summary(store, source=None):
    query = ("SELECT source,state,COUNT(*) intervals,"
             "SUM(interval_end-interval_start) seconds FROM coverage")
    args = ()
    if source:
        query += " WHERE source=?"
        args = (source,)
    query += " GROUP BY source,state"
    return store.rows(query, args)