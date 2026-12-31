import { useEffect, useRef, useState } from 'react';
import { api } from './api';
import { QuestionCard, type Outcome } from './QuestionCard';
import { plural, relativeTime } from './time';
import type { NextItem, Submit } from './types';

interface Props {
  course: string;
  concept?: string; // set when the learner picked a concept to study
  onExit: () => void;
}

export function Session({ course, concept, onExit }: Props) {
  const [item, setItem] = useState<NextItem | null>(null);
  const [stage, setStage] = useState<'learn' | 'question'>('question');
  const [round, setRound] = useState(0);
  const [done, setDone] = useState(0);
  const [error, setError] = useState('');
  const forced = useRef(concept);

  async function load() {
    setItem(null);
    setError('');
    try {
      const next = await api.next(course, forced.current);
      forced.current = undefined; // only the first item is forced
      setItem(next);
      setStage(next.kind === 'new' && next.learn ? 'learn' : 'question');
      setRound((r) => r + 1);
    } catch (e) {
      setError((e as Error).message);
    }
  }
  useEffect(() => { load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  if (error) return <div><p className="error" role="alert">{error}</p><button onClick={onExit}>Back to the map</button></div>;
  if (!item) return <p className="muted">Loading...</p>;

  if (item.kind === 'done') {
    return (
      <section className="done">
        <h2>You're done for now</h2>
        <p>{plural(done, 'question')} answered this session.</p>
        {item.capReached && <p>You've reached your daily limit for new concepts. Change it in Settings on the map or pick a concept to study directly.</p>}
        {item.nothingToStart && <p>You've started every concept that has questions so far.</p>}
        {item.nextDueAt && <p>Your next review is due {relativeTime(item.nextDueAt)}.</p>}
        <div className="actions"><button className="primary" onClick={onExit}>Back to the map</button></div>
      </section>
    );
  }

  const q = item.question;
  const submit = async (payload: Submit, responseMs: number): Promise<Outcome> => {
    const res = await api.answer({ ...payload, conceptId: q.conceptId, questionId: q.id, responseMs });
    if ('needsSelfGrade' in res) return { kind: 'self', keyPoints: res.keyPoints, sourceUrl: res.sourceUrl, reason: res.reason, detail: res.detail, grader: res.grader };
    return { kind: 'graded', result: res };
  };

  return (
    <div>
      <header className="crumb">
        <button className="link" onClick={onExit}>Map</button>
        <span>{item.concept.sessionTitle}: {item.concept.title}</span>
        {item.kind === 'review' && item.remainingDue > 0 && <span className="muted">{plural(item.remainingDue, 'more review')} after this</span>}
      </header>

      {stage === 'learn' && item.kind === 'new' && item.learn && (
        <section className="learn">
          <p className="meta">New concept{!item.learn.reviewed && <span className="draft">Draft, not reviewed yet</span>}</p>
          <h2>{item.concept.title}</h2>
          {item.learn.summary.split(/\n\s*\n/).map((para, i) => <p key={i} className="reading">{para}</p>)}
          <p className="note">
            Read more:{' '}
            {item.learn.sourceUrls.map((u, i) => (
              <span key={u}>{i > 0 && ', '}<a href={u} target="_blank" rel="noreferrer">{new URL(u).pathname.replace(/^\/docs\//, '')}</a></span>
            ))}
          </p>
          <div className="actions"><button className="primary" onClick={() => setStage('question')}>Start the question</button></div>
        </section>
      )}

      {stage === 'question' && (
        <QuestionCard
          key={`${q.id}-${round}`}
          question={q}
          onSubmit={submit}
          onOverride={async (id, score) => (await api.override(id, score)).next}
          onNext={() => { setDone((d) => d + 1); load(); }}
        />
      )}
    </div>
  );
}
