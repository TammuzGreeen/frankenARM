"""Independent durable job/source state; no ARM identifiers or database."""
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path


class Store:
    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA foreign_keys=ON')
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS cycles (
                id TEXT PRIMARY KEY, drive TEXT NOT NULL, category TEXT NOT NULL,
                state TEXT NOT NULL, evidence TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS sources (
                cycle_id TEXT NOT NULL REFERENCES cycles(id), source_id INTEGER NOT NULL,
                path TEXT NOT NULL UNIQUE, state TEXT NOT NULL, released_path TEXT,
                evidence TEXT NOT NULL DEFAULT '{}', PRIMARY KEY(cycle_id, source_id));
            CREATE TABLE IF NOT EXISTS source_decisions (
                cycle_id TEXT NOT NULL REFERENCES cycles(id), source_id INTEGER NOT NULL,
                decision TEXT NOT NULL, reason TEXT NOT NULL,
                PRIMARY KEY(cycle_id, source_id));
            CREATE UNIQUE INDEX IF NOT EXISTS active_drive ON cycles(drive)
              WHERE state IN ('captured','scanning','extracting','recognizing');
            CREATE TABLE IF NOT EXISTS source_actions (
                cycle_id TEXT NOT NULL REFERENCES cycles(id), source_id INTEGER NOT NULL,
                intent TEXT NOT NULL, facts TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(cycle_id,source_id));
            CREATE TABLE IF NOT EXISTS manual_deletions (
                request_id TEXT PRIMARY KEY, cycle_id TEXT NOT NULL,
                source_id INTEGER NOT NULL, phase TEXT NOT NULL,
                original TEXT NOT NULL, staged TEXT NOT NULL,
                identity TEXT NOT NULL, actor TEXT, requested_at TEXT NOT NULL,
                committed_at TEXT, completed_at TEXT,
                UNIQUE(cycle_id,source_id),
                FOREIGN KEY(cycle_id,source_id) REFERENCES sources(cycle_id,source_id));
        ''')
        self.db.commit()

    def create(self, drive, category='unknown', evidence=None):
        cycle = uuid.uuid4().hex
        with self.db:
            self.db.execute('INSERT INTO cycles(id,drive,category,state,evidence) VALUES(?,?,?,?,?)',
                            (cycle, drive, category, 'captured', json.dumps(evidence or {})))
        return cycle

    def state(self, cycle, state):
        with self.db:
            if not self.db.execute('SELECT 1 FROM cycles WHERE id=?', (cycle,)).fetchone():
                raise KeyError(cycle)
            self.db.execute('UPDATE cycles SET state=? WHERE id=?', (state, cycle))

    def technical_category(self, cycle, category):
        """Refine video/audio identity only after physical extraction, never change extractor kind."""
        with self.db:
            row = self.db.execute('SELECT category,state FROM cycles WHERE id=?', (cycle,)).fetchone()
            if row is None or row['state'] != 'extracting' or category not in (
                    ('movie', 'tv') if row['category'] in ('movie', 'tv') else
                    ('music', 'audiobook') if row['category'] in ('music', 'audiobook') else ()):
                raise ValueError('unsafe category refinement')
            if row['category'] == 'tv' and category == 'movie':
                # A season printed on the disc outranks a vision pass that saw
                # no TV; never let the weaker signal undo the label refinement.
                evidence = json.loads(self.db.execute(
                    'SELECT evidence FROM cycles WHERE id=?', (cycle,)).fetchone()['evidence'])
                if evidence.get('category_refinement') or evidence.get('operator_findings'):
                    evidence['category_downgrade_refused'] = {'from': 'tv', 'to': 'movie'}
                    self.db.execute('UPDATE cycles SET evidence=? WHERE id=?',
                                    (json.dumps(evidence), cycle))
                    return
            self.db.execute('UPDATE cycles SET category=? WHERE id=?', (category, cycle))

    def set_video_category(self, cycle, category):
        """Operator correction of a finished video cycle (movie/tv only, state review)."""
        with self.db:
            row = self.db.execute('SELECT category,state FROM cycles WHERE id=?', (cycle,)).fetchone()
            if (row is None or row['state'] != 'review' or category not in ('movie', 'tv')
                    or row['category'] not in ('movie', 'tv')):
                raise ValueError('category can only be changed between movie and tv on a reviewed video cycle')
            self.db.execute('UPDATE cycles SET category=? WHERE id=?', (category, cycle))

    def record(self, cycle, key, value):
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            row = self.db.execute('SELECT evidence FROM cycles WHERE id=?', (cycle,)).fetchone()
            if row is None:
                raise KeyError(cycle)
            evidence = json.loads(row['evidence'])
            evidence[key] = value
            self.db.execute('UPDATE cycles SET evidence=? WHERE id=?', (json.dumps(evidence), cycle))

    def cycle(self, cycle):
        row = self.db.execute('SELECT * FROM cycles WHERE id=?', (cycle,)).fetchone()
        return dict(row) if row else None

    def reserve(self, cycle, source, path):
        with self.db:
            self.db.execute('INSERT INTO sources(cycle_id,source_id,path,state) VALUES(?,?,?,?)',
                            (cycle, source, str(path), 'queued'))

    def requeue(self, cycle, source):
        """Make a failed source readable again; its verified siblings are untouched."""
        with self.db:
            cur = self.db.execute("UPDATE sources SET state='queued', evidence='{}' "
                                  "WHERE cycle_id=? AND source_id=? AND state<>'complete'",
                                  (cycle, source))
            if cur.rowcount != 1:
                raise KeyError((cycle, source))

    def decisions(self, cycle, plan):
        with self.db:
            for decision in ('selected', 'deferred', 'skipped'):
                for source in plan.get(decision, []):
                    self.db.execute('INSERT INTO source_decisions VALUES (?,?,?,?)',
                                    (cycle, source, decision, plan['reason']))

    def source_state(self, cycle, source, state, evidence=None):
        with self.db:
            cur = self.db.execute('UPDATE sources SET state=?, evidence=? WHERE cycle_id=? AND source_id=?',
                                  (state, json.dumps(evidence or {}), cycle, source))
            if cur.rowcount != 1:
                raise KeyError((cycle, source))

    def source(self, cycle, source):
        row = self.db.execute('SELECT * FROM sources WHERE cycle_id=? AND source_id=?', (cycle, source)).fetchone()
        return dict(row) if row else None

    def intent(self, cycle, source):
        row = self.db.execute('SELECT * FROM source_actions WHERE cycle_id=? AND source_id=?',
                              (cycle, source)).fetchone()
        return dict(row) if row else None

    def set_intent(self, cycle, source, intent, facts=None, *, expected_intent=None):
        if intent not in ('detain', 'correct', 'publish', 'delete', 'release_corrected'):
            raise ValueError('invalid manual intent')
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            source_row = self.source(cycle, source)
            if not source_row:
                raise KeyError((cycle, source))
            if source_row['state'] in ('released', 'deleted', 'deleting'):
                raise ValueError('source is published, deleted or has durable deletion pending')
            if intent != 'detain' and source_row['state'] in ('queued', 'writing'):
                raise ValueError('media processing must finish before this action')
            previous = self.intent(cycle, source)
            if expected_intent is not None and previous != expected_intent:
                raise ValueError('saved human correction changed; refresh before releasing')
            if previous:
                request_id = json.loads(previous['facts']).get('request_id')
                if request_id:
                    request_file = self.path.parent / 'manual-requests' / (request_id + '.json')
                    if intent != 'detain' and request_file.is_file():
                        pending = json.loads(request_file.read_text()).get('state')
                        # The cycle-level human release can supersede an unstarted
                        # Correct request. A running host action must finish first.
                        supersede = (intent == 'release_corrected' and
                                     previous['intent'] == 'correct' and pending == 'requested')
                        if pending in ('requested', 'attempted') and not supersede:
                            raise ValueError('a host action is already pending; check its status first')
            self.db.execute('INSERT INTO source_actions(cycle_id,source_id,intent,facts) '
                'VALUES(?,?,?,?) ON CONFLICT(cycle_id,source_id) DO UPDATE SET '
                'intent=excluded.intent,facts=excluded.facts,updated_at=CURRENT_TIMESTAMP',
                (cycle, source, intent, json.dumps(facts or {})))
            row = self.cycle(cycle)
            history = json.loads(row['evidence']).get('manual_history', [])
            history.append({'source_id': source, 'intent': intent, 'facts': facts or {},
                            'at': datetime.now(timezone.utc).isoformat()})
            evidence = json.loads(row['evidence'])
            evidence['manual_history'] = history
            self.db.execute('UPDATE cycles SET evidence=? WHERE id=?', (json.dumps(evidence), cycle))

    def sources(self, cycle):
        return [dict(r) for r in self.db.execute('SELECT * FROM sources WHERE cycle_id=? ORDER BY source_id', (cycle,))]

    def has_unfinished(self):
        """True if a job is recorded as running, whether it still is or not."""
        return self.db.execute(
            "SELECT 1 FROM sources WHERE state IN ('queued','writing') UNION ALL "
            "SELECT 1 FROM cycles WHERE state IN ('captured','scanning','extracting','recognizing') "
            "LIMIT 1").fetchone() is not None

    def reconcile(self, drive=None):
        """Never infer a successful rip from an orphaned file after restart."""
        with self.db:
            if drive is None:
                self.db.execute("UPDATE sources SET state='interrupted' WHERE state IN ('queued','writing')")
                self.db.execute("UPDATE cycles SET state='interrupted' WHERE state IN ('captured','scanning','extracting','recognizing')")
            else:
                self.db.execute("UPDATE sources SET state='interrupted' WHERE state IN ('queued','writing') "
                                "AND cycle_id IN (SELECT id FROM cycles WHERE drive=?)", (drive,))
                self.db.execute("UPDATE cycles SET state='interrupted' WHERE drive=? "
                                "AND state IN ('captured','scanning','extracting','recognizing')", (drive,))

    def close(self):
        self.db.close()
