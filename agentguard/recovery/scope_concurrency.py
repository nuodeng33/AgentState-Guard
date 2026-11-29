"""Compare verified directory ancestry before allowing simultaneous managed runs."""
import json


def conflict_reason(left, right):
    unknown = 'EXECUTION_SCOPE_CONFLICT_UNVERIFIED'
    if not left or not right or not left.get('chain') or not right.get('chain'):
        return unknown
    if left.get('domain') == right.get('domain') == 'NATIVE':
        if left.get('kind') != right.get('kind'):
            return unknown
    elif left.get('domain') == right.get('domain') == 'WSL':
        if left.get('disk') != right.get('disk'):
            return unknown
    else:
        if {(left.get('domain'), left.get('kind')), (right.get('domain'), right.get('kind'))} == {
            ('WSL', 'LOCAL_FS'), ('NATIVE', 'LOCAL_DRIVE')
        }:
            return None
        return unknown
    if left['chain'][0] in right['chain'] or right['chain'][0] in left['chain']:
        return 'EXECUTION_WRITER_BUSY'
    return None


def active_run_conflict(connection, scope_id, location):
    # Called inside the same write transaction that reserves the new run.
    rows = connection.execute("""SELECT scope_id,json_extract(input_json,'$.execution_location')
        FROM work_runs WHERE state IN ('QUEUED','DISPATCHING','RUNNING','WAITING_APPROVAL',
        'WAITING_INPUT','CANCELLING','FINALIZING','UNCERTAIN')""")
    for other_scope, encoded in rows:
        if other_scope == scope_id:
            return 'EXECUTION_WRITER_BUSY'
        conflict = conflict_reason(location, json.loads(encoded) if encoded else None)
        if conflict:
            return conflict
    return None
