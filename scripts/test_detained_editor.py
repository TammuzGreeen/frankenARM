"""Optional real-browser fixture test. Never reads or deletes production media."""
import hashlib
import json
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright, expect

from uarm.config import load
from uarm.manual import process_requests
from uarm.store import Store
from uarm.web import App


def main():
    state = Path('state').resolve()
    state.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=state, prefix='editor-fixture-') as tmp:
        root = Path(tmp)
        with Store(root/'uarm.db') as store:
            cycle = store.create('fixture-drive', 'movie', {'simulated':False,
                'execution_mode':'production', 'disc_format':'bluray',
                'recognition':[{'model':'fixture', 'fields':{'title':'Fixture Film'}}]})
            path = root/'detention'/cycle/'source-1'/f'DETAINED_{cycle}_source1.mkv'
            path.parent.mkdir(parents=True)
            path.write_bytes(b'SYNTHETIC FIXTURE; NOT PHYSICAL MEDIA')
            store.reserve(cycle, 1, path)
            store.source_state(cycle, 1, 'failed', {'verified':False,
                'sha256':hashlib.sha256(path.read_bytes()).hexdigest(), 'error':'fixture incomplete'})
            delete_path = root/'detention'/cycle/'source-2'/f'DETAINED_{cycle}_source2.mkv'
            delete_path.parent.mkdir()
            delete_path.write_bytes(b'SECOND SYNTHETIC FIXTURE')
            store.reserve(cycle, 2, delete_path)
            store.source_state(cycle, 2, 'failed', {'verified':False, 'error':'fixture incomplete'})
            store.state(cycle, 'review')
        config = load(root/'.no-env', environ={'UARM_STATE':str(root)})
        server = App(('127.0.0.1', 0), root, config=config)
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page(viewport={'width':1280, 'height':900})
                    errors = []
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    page.goto(f'http://127.0.0.1:{server.server_port}')
                    page.evaluate('(cycle) => detail(cycle)', cycle)
                    page.get_by_role('button', name='Review / assign this source', exact=True).first.click()
                    expect(page.locator('input[name=title]')).to_have_value('Fixture Film')
                    page.locator('input[name=title]').fill('Human Corrected')
                    # Category changes and narrow-screen reflow must not discard edits.
                    page.set_viewport_size({'width':390, 'height':844})
                    expect(page.locator('input[name=title]')).to_have_value('Human Corrected')
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    page.once('dialog', lambda dialog: dialog.dismiss())
                    page.get_by_role('button', name='Publish despite warnings', exact=False).click()
                    assert not (root/'manual-requests').exists()
                    page.once('dialog', lambda dialog: dialog.accept())
                    page.get_by_role('button', name='Publish despite warnings', exact=False).click()
                    expect(page.get_by_role('button', name='Check host result')).to_be_visible()
                    assert len(list((root/'manual-requests').glob('*.json'))) == 1
                    # Force a host-side collision: the correction must survive
                    # both the queue acknowledgement and the failed host move.
                    from uarm.workflow import destination
                    from datetime import datetime, timezone
                    relative = destination('movie', {'title':'Human Corrected', 'source_id':1}, 1)
                    collision = root/'released'/relative.parts[0]/datetime.now(timezone.utc).strftime('%Y-%m-%d')/Path(*relative.parts[1:])
                    collision.parent.mkdir(parents=True)
                    collision.write_bytes(b'OTHER FIXTURE; MUST NOT OVERWRITE')
                    report = process_requests(root, root/'released')
                    assert report[0]['state'] == 'blocked', report
                    page.get_by_role('button', name='Check host result').click()
                    expect(page.locator('input[name=title]')).to_have_value('Human Corrected')
                    assert path.exists()
                    page.locator('input[name=title]').fill('Human Final')
                    page.once('dialog', lambda dialog: dialog.accept())
                    page.get_by_role('button', name='Publish despite warnings', exact=False).click()
                    expect(page.get_by_role('button', name='Check host result')).to_be_visible()
                    report = process_requests(root, root/'released')
                    assert report[0]['state'] == 'completed', report
                    assert not path.exists()
                    assert Path(report[0]['path']).is_file()
                    page.get_by_role('button', name='Check host result').click()
                    expect(page.get_by_role('button', name='Review / assign this source', exact=True)).to_have_count(1)
                    page.get_by_role('button', name='Review / assign this source', exact=True).click()
                    page.once('dialog', lambda dialog: dialog.accept())
                    page.get_by_role('button', name='Delete detained file', exact=False).click()
                    expect(page.get_by_role('button', name='Check host result')).to_be_visible()
                    report = process_requests(root, root/'released')
                    assert report[0]['state'] == 'completed', report
                    page.get_by_role('button', name='Check host result').click()
                    assert not delete_path.exists()
                    assert collision.read_bytes() == b'OTHER FIXTURE; MUST NOT OVERWRITE'
                    with Store(root/'uarm.db') as store:
                        assert store.source(cycle, 1)['state'] == 'released'
                        assert store.source(cycle, 2)['state'] == 'deleted'
                        assert 'manual_history' in json.loads(store.cycle(cycle)['evidence'])
                    assert not errors, errors
                    print('PASS: desktop/mobile prefill, override confirmation, failed move edit retention, collision protection, publish/move, delete/history')
                finally:
                    browser.close()
        finally:
            server.shutdown()
            worker.join()
            server.server_close()


if __name__ == '__main__':
    main()
