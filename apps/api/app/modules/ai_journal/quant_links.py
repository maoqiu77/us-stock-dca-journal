from .capabilities import capabilities
from .store import fail


def link_run(store, board, session_id, run_id, resolver=None):
    session = store.session(session_id)
    key = session['instrument_key']
    if not key or not capabilities(board, key, resolver)['quant_eligible']:
        fail('quant_not_supported', 422)
    instrument = board.catalog.resolve(key)
    completed = [turn for turn in session['turns'] if turn['status'] == 'completed']
    if not completed:
        fail('completed_session_required', 422)
    question = completed[-1]['snapshot']['request']['question']
    store.link_quant_run(run_id, session_id, question, {instrument.symbol, instrument.symbol.replace('.', '-')})
    return {'run_id': run_id, 'session_id': session_id}
