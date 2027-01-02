import { afterEach, describe, expect, test } from 'bun:test';
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { loadCourses, parseContent, shuffleOptions } from '../src/content';

const coursesDir = path.resolve(import.meta.dir, '../../courses');
const [course] = loadCourses(coursesDir);
const scenario = course.concepts.filter((c) => c.gate === 'mastery');
const core = course.concepts.filter((c) => c.gate !== 'mastery');

describe('the bundled ClickHouse course', () => {
  test('every one of the 31 concepts has content', () => {
    expect(course.concepts.filter((c) => c.questions.length === 0).map((c) => c.id)).toEqual([]);
  });

  test('fundamentals keeps its four answer keys after option shuffling', () => {
    const questions = core.filter((c) => c.sessionId === 'fundamentals').flatMap((c) => c.questions);
    const keys = Object.fromEntries(questions.filter((q) => q.type === 'mcq')
      .map((q) => [q.id, q.options![q.answer!]]));
    expect(keys).toEqual({
      'clickhouse.introduction.q1': 'Column-oriented storage for analytical workloads',
      'clickhouse.introduction.q2': 'It can avoid reading the 77 unused columns',
      'clickhouse.first-queries.q1': 'ENGINE',
      'clickhouse.first-queries.q2': '9000 and 8123',
    });
  });

  test('fundamentals grades the requested skills without requiring a latency target', () => {
    const questions = core.filter((c) => c.sessionId === 'fundamentals').flatMap((c) => c.questions);
    const points = (id: string) => questions.find((q) => q.id === 'clickhouse.' + id)!.keyPoints!;
    expect(questions).toHaveLength(9);
    expect(points('introduction.q3')).toHaveLength(4);
    expect(points('introduction.q4')).toHaveLength(4);
    expect(points('introduction.q4').join(' ')).not.toMatch(/second|latency/i);
    expect(points('introduction.q5')).toHaveLength(4);
    const setup = points('first-queries.q3');
    expect(setup).toHaveLength(5);
    expect(setup.some((point) => /count/i.test(point))).toBe(true);
    expect(setup.some((point) => /batch/i.test(point))).toBe(true);
    const driver = points('first-queries.q4');
    expect(driver).toHaveLength(4);
    expect(driver.join(' ')).toContain('9000');
    expect(driver.join(' ')).not.toContain('config.d');
  });

  test('storage keeps the intended answers after shuffling, including the version and granule cases', () => {
    const questions = core.filter((c) => c.sessionId === 'storage').flatMap((c) => c.questions);
    const keys = Object.fromEntries(questions.filter((q) => q.type === 'mcq')
      .map((q) => [q.id, q.options![q.answer!]]));
    expect(keys).toEqual({
      'clickhouse.mergetree.storage.q1': 'One or more new immutable parts',
      'clickhouse.mergetree.storage.q2': 'Depot 7 at 08:00',
      'clickhouse.mergetree.storage.q3': 'It can contain up to 8,192 rows.',
      'clickhouse.integrations.q1': 'SELECT and INSERT',
      'clickhouse.integrations.q2': 'S3Queue',
      'clickhouse.integrations.q3': 'A named mapping to the remote table',
      'clickhouse.mergetree.merges.q1': 'Combine smaller parts in the same partition',
      'clickhouse.mergetree.merges.q2': 'The part has no merges in its history.',
      'clickhouse.mergetree.merges.q3': 'They become inactive and await cleanup.',
      'clickhouse.mergetree.merges.q4': 'Only the higher version, version 7',
      'clickhouse.mutations.q1': 'Mutations',
      'clickhouse.mutations.q2': 'city',
      'clickhouse.mutations.q3': 'It skips masked rows before physical cleanup.',
      'clickhouse.storage-policies.q1': 'system.storage_policies',
      'clickhouse.storage-policies.q2': 'Policy, then volume, then disk',
      'clickhouse.storage-policies.q3': 'Add archive to backups.allowed_disk',
    });
  });

  test('storage checklists cover the requested checks and allow alternative ingestion strategies', () => {
    const questions = core.filter((c) => c.sessionId === 'storage').flatMap((c) => c.questions);
    const points = (id: string) => questions.find((q) => q.id === 'clickhouse.' + id)!.keyPoints!;
    expect(questions).toHaveLength(26);
    expect(questions.flatMap((q) => q.keyPoints ?? [])).toHaveLength(44);
    expect(points('integrations.q4').join(' ')).not.toContain('S3Queue');
    expect(points('integrations.q4').join(' ')).toContain('retry a partial load');
    expect(points('integrations.q5').join(' ')).toContain('missed refreshes');
    expect(points('integrations.q5').join(' ')).not.toMatch(/INSERT/i);
    expect(points('integrations.q5').join(' ')).toContain('15 minutes');
    expect(points('mergetree.merges.q6').join(' ')).toContain('system.merges');
    const deletion = points('mutations.q5');
    expect(deletion.some((point) => point.includes('lightweight_deletes_sync'))).toBe(true);
    expect(deletion.some((point) => point.includes('later merge'))).toBe(true);
    const space = points('storage-policies.q5').join(' ');
    expect(space).toContain('max_data_part_size');
    expect(space).toContain('unreserved_space');
  });

  test('distributed architecture keeps its answer keys after shuffling without a length clue', () => {
    const questions = core.filter((c) => c.sessionId === 'distributed').flatMap((c) => c.questions);
    const mcqs = questions.filter((q) => q.type === 'mcq');
    const keys = Object.fromEntries(mcqs.map((q) => [q.id, q.options![q.answer!]]));
    expect(keys).toEqual({
      'clickhouse.keeper.q1': 'The shared replication log and metadata',
      'clickhouse.keeper.q2': 'No. Their peer protocols differ.',
      'clickhouse.keeper.q3': 'The process answers on its client port.',
      'clickhouse.replication.q1': "Only the replicated table's data",
      'clickhouse.replication.q2': 'Keeper or ZooKeeper',
      'clickhouse.replication.q3': 'Tables are read-only while it retries.',
      'clickhouse.networking.q1': '9009',
      'clickhouse.networking.q2': '9181 then 9234',
      'clickhouse.networking.q3': 'A server override in config.d/',
      'clickhouse.distributed-ddl.q1': 'Only on the node that ran it',
      'clickhouse.distributed-ddl.q2': 'The same path and distinct replica names',
      'clickhouse.distributed-ddl.q3': 'The host may still be missing the table.',
      'clickhouse.distributed-writes.q1': 'Group rows by shard and write to one replica per group.',
      'clickhouse.distributed-writes.q2': 'Which shard should receive the row',
      'clickhouse.distributed-writes.q3': 'The other replica fetches the replicated part.',
      'clickhouse.distributed-reads.q1': 'In the target tables on the shards',
      'clickhouse.distributed-reads.q2': 'WHERE customer_id = 42',
      'clickhouse.distributed-reads.q3': "Read all replicas' logs and rank the dashboard user's successful initial queries.",
    });
    for (const q of mcqs) {
      const choices = q.options!;
      expect(choices.some((s, i) => i !== q.answer && s.length >= choices[q.answer!].length), q.id).toBe(true);
    }
  });

  test('distributed scenarios distinguish delivery, replication and safe shard pruning', () => {
    const concepts = core.filter((c) => c.sessionId === 'distributed');
    expect(concepts).toHaveLength(6);
    for (const concept of concepts) {
      expect(concept.questions.map((q) => q.type)).toEqual(['mcq', 'mcq', 'mcq', 'free_text', 'application']);
      for (const q of concept.questions.slice(3)) expect(q.keyPoints, q.id).toHaveLength(4);
    }
    const points = (id: string) => concepts.flatMap((c) => c.questions)
      .find((q) => q.id === 'clickhouse.' + id)!.keyPoints!.join(' ');
    expect(points('keeper.q5')).toContain('Two of three');
    expect(points('replication.q4')).toContain('permanent loss');
    expect(points('networking.q5')).toContain('system.replication_queue');
    expect(points('distributed-ddl.q5')).toContain('same Keeper path');
    expect(points('distributed-writes.q4')).toContain('distributed_foreground_insert=0 permits background forwarding');
    const mismatch = points('distributed-writes.q5');
    expect(mismatch).toContain('system.distribution_queue');
    expect(mismatch).toContain('system.replication_queue');
    expect(points('distributed-reads.q5')).toContain('all-shard baseline');
  });

  test('performance questions keep their intended answers after shuffling without a length clue', () => {
    const questions = core.filter((c) => c.sessionId === 'performance').flatMap((c) => c.questions);
    const mcqs = questions.filter((q) => q.type === 'mcq');
    expect(Object.fromEntries(mcqs.map((q) => [q.id, q.options![q.answer!]]))).toEqual({
      'clickhouse.monitoring.q1': 'metrics, events, asynchronous_metrics',
      'clickhouse.monitoring.q2': '/dashboard',
      'clickhouse.monitoring.q3': 'The node answered the HTTP health check',
      'clickhouse.query-diagnostics.q1': "type = 'QueryFinish' AND is_initial_query = 1",
      'clickhouse.query-diagnostics.q2': 'They share a normalized query pattern',
      'clickhouse.query-diagnostics.q3': '12 granules',
      'clickhouse.query-parallelism.q1': 'Up to eight query processing threads',
      'clickhouse.query-parallelism.q2': 'They can avoid reading extra blocks in parallel',
      'clickhouse.query-parallelism.q3': 'system.merges with is_mutation = 0',
      'clickhouse.memory-management.q1': 'Tracked memory for this query on that host',
      'clickhouse.memory-management.q2': '48 GiB',
      'clickhouse.memory-management.q3': 'system.processes.memory_usage',
      'clickhouse.disk-usage.q1': "storage_policy = 'hot_cold'",
      'clickhouse.disk-usage.q2': 'Eligible parts can move to the next volume',
      'clickhouse.disk-usage.q3': 'Yes, a reader can delay their removal',
    });
    for (const q of mcqs) {
      const choices = q.options!;
      expect(choices.some((s, i) => i !== q.answer && s.length >= choices[q.answer!].length), q.id).toBe(true);
    }
  });

  test('performance checklists distinguish live evidence, historical failures and remaining capacity', () => {
    const concepts = core.filter((c) => c.sessionId === 'performance');
    expect(concepts).toHaveLength(5);
    for (const c of concepts) {
      expect(c.questions.map((q) => q.type)).toEqual(['mcq', 'mcq', 'mcq', 'free_text', 'application']);
      for (const q of c.questions.slice(3)) expect(q.keyPoints, q.id).toHaveLength(4);
    }
    const points = (id: string) => concepts.flatMap((c) => c.questions)
      .find((q) => q.id === 'clickhouse.' + id)!.keyPoints!.join(' ');
    expect(points('monitoring.q4')).toContain('system.metric_log');
    expect(points('monitoring.q5')).toContain('system.replication_queue');
    expect(points('query-diagnostics.q5')).toContain('p95');
    expect(points('query-parallelism.q5')).toContain('UserTimeMicroseconds');
    expect(points('memory-management.q4')).toContain('5 GiB');
    expect(points('memory-management.q5')).toContain('system.query_log');
    expect(points('memory-management.q5')).toContain('max_bytes_before_external_group_by');
    expect(points('disk-usage.q4')).toContain('MovePart');
    expect(points('disk-usage.q5')).toContain('15% remains available');
  });

  test('operations and practical scenarios retain their answers after shuffling', () => {
    const operations = core.filter((c) => c.sessionId === 'operations');
    const questions = [...operations, ...scenario].flatMap((c) => c.questions);
    expect(questions).toHaveLength(45);
    const mcqs = questions.filter((q) => q.type === 'mcq');
    const keys = Object.fromEntries(mcqs.map((q) => [q.id, q.options![q.answer!]]));
    expect(keys).toEqual({
      'clickhouse.access-control.q1': 'A role with the required privileges',
      'clickhouse.access-control.q2': 'An hourly quota keyed by user_name',
      'clickhouse.access-control.q3': 'WITH GRANT OPTION for that SELECT',
      'clickhouse.backup.q1': "base_backup = Disk('archive', 'weekly.zip')",
      'clickhouse.backup.q2': 'Restore Tuesday with Sunday still accessible',
      'clickhouse.backup.q3': "The service account's write access to the destination path",
      'clickhouse.deployment.q1': 'In a separate file under config.d/',
      'clickhouse.deployment.q2': 'Test intermediate releases with shorter version gaps',
      'clickhouse.deployment.q3': 'Keep Keeper stable and schedule it separately',
      'clickhouse.scenario.data-loading.q1': 'Read the object with s3() and LIMIT 10',
      'clickhouse.scenario.too-many-parts.q1': 'Active part counts and sizes by partition over time',
      'clickhouse.scenario.slow-dashboard.q1': 'EXPLAIN indexes = 1 for the filtered SELECT',
      'clickhouse.scenario.memory-limit.q1': 'The query reached its tracked limit on this server',
      'clickhouse.scenario.disk-pressure.q1': 'The new part and its inputs coexist during replacement',
      'clickhouse.scenario.cluster-design.q1': '1,000 GB across the cluster',
      'clickhouse.scenario.readonly-replica.q1': 'is_readonly and is_session_expired in system.replicas',
      'clickhouse.scenario.access-control.q1': 'Test a separate SQL identity before switching',
      'clickhouse.scenario.disaster-recovery.q1': 'Recover the referenced base and restore the incremental',
      'clickhouse.scenario.upgrade.q1': 'Older binaries may be unable to read the new state',
    });
    for (const q of mcqs) {
      const choices = q.options!;
      expect(choices.some((s, i) => i !== q.answer && s.length >= choices[q.answer!].length), q.id).toBe(true);
    }
  });

  test('operations and scenario checklists retain recovery dependencies and checks before proceeding', () => {
    const operations = core.filter((c) => c.sessionId === 'operations');
    expect(operations).toHaveLength(3);
    const questions = [...operations, ...scenario].flatMap((c) => c.questions);
    const written = questions.filter((q) => q.type !== 'mcq');
    expect(written).toHaveLength(26);
    for (const q of written) expect(q.keyPoints, q.id).toHaveLength(4);
    const points = (id: string) => written.find((q) => q.id === 'clickhouse.' + id)!.keyPoints!.join(' ');
    expect(points('access-control.q4')).toContain('user_name');
    expect(points('backup.q4')).toContain('Sunday accessible');
    expect(points('deployment.q4')).toContain('write quorum');
    expect(points('scenario.too-many-parts.q2')).toContain('wait_for_async_insert = 1');
    expect(points('scenario.cluster-design.q3')).toContain('system.distribution_queue');
    expect(points('scenario.readonly-replica.q2')).toContain('is_session_expired');
    expect(points('scenario.readonly-replica.q3')).toContain('zookeeper_path');
    expect(points('scenario.access-control.q3')).toContain('user_name');
    expect(points('scenario.access-control.q3')).toContain('100 SELECT');
    expect(points('scenario.disaster-recovery.q2')).toContain('30 minutes');
    expect(points('scenario.disaster-recovery.q2')).toContain('two hours');
    expect(points('scenario.upgrade.q3')).toContain('system.replication_queue');
    expect(points('scenario.upgrade.q3')).toContain('Pause');
  });

  test('dashboard diagnosis identifies client traffic separately from initial queries', () => {
    const reads = core.find((c) => c.id === 'clickhouse.distributed-reads')!;
    const question = reads.questions.find((q) => q.id === 'clickhouse.distributed-reads.q3')!;
    expect(question.prompt).toContain('dedicated ClickHouse user');
    for (const text of [reads.learn!.summary, question.explanation!]) {
      expect(text).toContain('is_initial_query = 1');
      expect(text).toContain('QueryFinish');
      expect(text).toMatch(/internal work/i);
    }
  });

  test('backup diagnosis assumes the disk is approved and checks filesystem access', () => {
    const backup = core.flatMap((c) => c.questions).find((q) => q.id === 'clickhouse.backup.q3')!;
    expect(backup.prompt).toContain('backups.allowed_disk');
    expect(backup.prompt).toContain('filesystem permission');
    expect(backup.options![backup.answer!]).toContain('write access');
  });

  test('every core concept has a learn step with a source, and at least 3 questions', () => {
    for (const c of core) {
      expect(c.learn, c.id).not.toBeNull();
      expect(c.learn!.sourceUrls.length, c.id).toBeGreaterThan(0);
      expect(c.learn!.sourceUrls.every((u) => u.startsWith('https://clickhouse.com/docs/')), c.id).toBe(true);
      expect(c.questions.length, c.id).toBeGreaterThanOrEqual(4);
    }
  });

  test('every core concept ends with a scenario (application) question for mature reviews', () => {
    for (const c of core) expect(c.questions.some((q) => q.type === 'application'), c.id).toBe(true);
  });

  test('every concept mixes question types so the difficulty ladder has rungs', () => {
    for (const c of core) {
      expect(c.questions.some((q) => q.type === 'mcq'), `${c.id} mcq`).toBe(true);
      expect(c.questions.some((q) => q.type === 'free_text' || q.type === 'application'), `${c.id} written`).toBe(true);
    }
  });

  test('scenario concepts have no learn step and are all scenario-style', () => {
    expect(scenario.length).toBe(10);
    for (const c of scenario) {
      expect(c.learn, c.id).toBeNull();
      expect(c.questions.filter((q) => q.type === 'application').length, c.id).toBeGreaterThanOrEqual(2);
      expect(c.questions.some((q) => q.type === 'mcq'), c.id).toBe(true);
    }
  });

  test('every question cites a docs page, and rubrics are not empty', () => {
    for (const c of course.concepts) {
      for (const q of c.questions) {
        expect(q.sourceUrl?.startsWith('https://clickhouse.com/docs/'), q.id).toBe(true);
        if (q.type !== 'mcq') expect(q.keyPoints!.length, q.id).toBeGreaterThanOrEqual(2);
        else {
          expect(new Set(q.options).size, `${q.id} duplicate options`).toBe(q.options!.length);
          expect(q.explanation, q.id).toBeTruthy();
        }
      }
    }
  });

  test('memory and upgrade scenarios keep all four readable criteria after YAML parsing', () => {
    const points = (id: string) => scenario.find((c) => c.id === 'clickhouse.scenario.' + id)!
      .questions.find((q) => q.id.endsWith('.q2'))!.keyPoints!;
    const memory = points('memory-limit');
    const upgrade = points('upgrade');
    expect(memory).toHaveLength(4);
    expect(memory[1]).toContain('max_memory_usage_for_user');
    expect(upgrade).toHaveLength(4);
    for (const [i, term] of ['config.d', 'target version', 'replica', 'logs'].entries()) {
      expect(upgrade[i]).toContain(term);
    }
  });

  test('question ids and prompts are unique', () => {
    const all = course.concepts.flatMap((c) => c.questions);
    expect(all).toHaveLength(135);
    expect(new Set(all.map((q) => q.id)).size).toBe(all.length);
    expect(new Set(all.map((q) => q.prompt)).size).toBe(all.length);
  });

  test('correct answers are spread across positions rather than always first', () => {
    const mcqs = course.concepts.flatMap((c) => c.questions).filter((q) => q.type === 'mcq');
    const counts = [0, 1, 2, 3].map((i) => mcqs.filter((q) => q.answer === i).length);
    for (const n of counts) expect(n / mcqs.length).toBeLessThan(0.45);
    for (const n of counts) expect(n).toBeGreaterThan(0);
  });

  test('all bundled questions and lessons carry an explicit review decision', () => {
    const questions = course.concepts.flatMap((c) => c.questions);
    expect(questions.filter((q) => !q.reviewed).map((q) => q.id)).toEqual([]);
    expect(core).toHaveLength(21);
    expect(core.filter((c) => c.learn?.reviewed !== true).map((c) => c.id)).toEqual([]);
    expect(scenario.filter((c) => c.learn !== null)).toHaveLength(0);
  });
});

describe('shuffleOptions', () => {
  test('is deterministic and keeps track of the right answer', () => {
    const opts = ['right', 'b', 'c', 'd'];
    const a = shuffleOptions('x.q1', opts, 0);
    const b = shuffleOptions('x.q1', opts, 0);
    expect(a).toEqual(b);
    expect(a.options[a.answer]).toBe('right');
    expect([...a.options].sort()).toEqual([...opts].sort());
  });
});

describe('content validation reports the file and field', () => {
  const temporary: string[] = [];
  afterEach(() => {
    for (const dir of temporary.splice(0)) rmSync(dir, { recursive: true, force: true });
  });

  function tmpCourse(content: string) {
    const dir = mkdtempSync(path.join(tmpdir(), 'arl-'));
    temporary.push(dir);
    mkdirSync(path.join(dir, 'c', 'content'), { recursive: true });
    writeFileSync(path.join(dir, 'c', 'curriculum.yaml'), 'course: {id: c, title: C}\nsessions:\n  - id: s\n    title: S\n    topics: [{id: t, title: T}]\n');
    writeFileSync(path.join(dir, 'c', 'content', 'c.t.yaml'), content);
    return dir;
  }
  const sample = { id: 'q1', prompt: 'Question', reviewed: false, source_url: 'https://example.org/reference' };
  const written = { ...sample, type: 'free_text', key_points: ['First', 'Second'] };
  const mcq = { ...sample, type: 'mcq', options: ['One', 'Two'], answer: 0 };
  const read = (question: object, learn?: object) =>
    parseContent('c.t.yaml', { concept: 'c.t', questions: [question], learn });

  test('reports the file, local question and position of an unquoted YAML mapping', () => {
    const dir = tmpCourse([
      'concept: c.t', 'questions:', '  - id: q2', '    type: application', '    prompt: Upgrade',
      '    reviewed: false', '    source_url: https://example.org/reference',
      '    key_points:', '      - Check the version', '      - Before: read the notes',
    ].join('\n'));
    expect(() => loadCourses(dir)).toThrow('c.t.yaml: q2.key_points[1]');
  });

  test('rejects blank, coerced or duplicated criteria and answer options', () => {
    for (const bad of ['', '   ', null, 7, true, ['value'], { Before: 'check' }, '[object Object]']) {
      expect(() => read({ ...written, key_points: ['valid', bad] })).toThrow('q1.key_points[1]');
      expect(() => read({ ...mcq, options: ['valid', bad] })).toThrow('q1.options[1]');
    }
    expect(() => read({ ...written, key_points: ['Check logs', ' check   LOGS '] })).toThrow('duplicates');
    expect(() => read({ ...mcq, options: ['One', ' one '] })).toThrow('duplicates');
  });

  test('rejects ambiguous numeric values and invalid explanatory text', () => {
    for (const answer of [null, false, '0', 0.5, -1]) {
      expect(() => read({ ...mcq, answer })).toThrow('valid option index');
    }
    expect(() => read({ ...mcq, difficulty: true })).toThrow('difficulty');
    expect(() => read({ ...mcq, explanation: { Reason: 'bad' } })).toThrow('q1.explanation');
  });

  test('requires explicit review flags and valid source links for questions and lessons', () => {
    const lesson = { summary: 'Lesson', reviewed: false, source_url: sample.source_url };
    for (const reviewed of ['false', 0, null, undefined]) {
      expect(() => read({ ...written, reviewed })).toThrow('q1.reviewed');
      expect(() => read(mcq, { ...lesson, reviewed })).toThrow('learn.reviewed');
    }
    for (const url of [undefined, {}, 'bad link', '/relative', 'javascript:test', 'https://', 'https://host/a b']) {
      expect(() => read({ ...written, source_url: url })).toThrow('q1.source_url');
      expect(() => read(mcq, { ...lesson, source_urls: [sample.source_url, url] })).toThrow('learn.source_urls[1]');
    }
    expect(read(mcq, lesson).learn?.sourceUrls).toEqual([sample.source_url]);
    expect(read({ ...written, reviewed: true }).questions[0].reviewed).toBe(true);
  });

  test('rejects an mcq whose answer index is out of range', () => {
    const dir = tmpCourse('concept: c.t\nquestions:\n  - {id: q, type: mcq, prompt: p, options: [a, b], answer: 5}\n');
    expect(() => loadCourses(dir)).toThrow(/valid option index/);
  });
  test('rejects a written question without key points', () => {
    const dir = tmpCourse('concept: c.t\nquestions:\n  - {id: q, type: free_text, prompt: p}\n');
    expect(() => loadCourses(dir)).toThrow(/key_points/);
  });
  test('rejects content for a concept that is not in the curriculum', () => {
    const dir = tmpCourse('concept: c.unknown\nquestions: []\n');
    expect(() => loadCourses(dir)).toThrow(/not in curriculum/);
  });
  test('rejects duplicate question ids', () => {
    const dir = tmpCourse('concept: c.t\nquestions:\n  - {id: q, type: free_text, prompt: p, reviewed: false, source_url: https://example.org/quiz, key_points: [a]}\n  - {id: q, type: free_text, prompt: p2, key_points: [a]}\n');
    expect(() => loadCourses(dir)).toThrow(/duplicate id/);
  });
});
