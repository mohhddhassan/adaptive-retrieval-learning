import { useRef, useState } from 'react';
import { relativeTime } from './time';
import type { AnswerResult, NextSchedule, PublicQuestion, Submit } from './types';

export type Outcome =
  | { kind: 'self'; keyPoints: string[]; sourceUrl: string | null; reason: 'no_grader' | 'error'; detail: string | null; grader: string }
  | { kind: 'graded'; result: AnswerResult }
  | { kind: 'advance' };

interface Props {
  question: PublicQuestion;
  onSubmit: (payload: Submit, responseMs: number) => Promise<Outcome>;
  onNext?: () => void;
  onOverride?: (attemptId: number, score: number) => Promise<NextSchedule>;
  nextLabel?: string;
}

const KIND: Record<PublicQuestion['type'], string> = {
  mcq: 'Multiple choice',
  free_text: 'Written answer',
  application: 'Scenario',
};

function verdict(q: PublicQuestion, r: AnswerResult): string {
  if (q.type === 'mcq') return r.unsure ? 'No problem, now you know' : r.score === 1 ? 'Correct' : 'Not quite';
  return r.score >= 0.9 ? 'Full marks' : r.score >= 0.5 ? 'Partly there' : 'Missed';
}

export function QuestionCard({ question: q, onSubmit, onNext, onOverride, nextLabel = 'Next' }: Props) {
  const started = useRef(Date.now());
  const [choice, setChoice] = useState<number | null | undefined>(undefined); // null = "I don't know"
  const [text, setText] = useState('');
  const [phase, setPhase] = useState<'answer' | 'self' | 'feedback'>('answer');
  const [self, setSelf] = useState<{ keyPoints: string[]; reason: 'no_grader' | 'error'; detail: string | null; grader: string } | null>(null);
  const [result, setResult] = useState<AnswerResult | null>(null);
  const [schedule, setSchedule] = useState<NextSchedule | null>(null);
  const [overridden, setOverridden] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const base = (): Submit => (q.type === 'mcq' ? { choice: choice ?? null } : { text });
  const canSubmit = q.type === 'mcq' ? choice !== undefined : text.trim().length > 0;

  async function send(extra: Submit = {}) {
    setBusy(true);
    setError('');
    try {
      const out = await onSubmit({ ...base(), ...extra }, Date.now() - started.current);
      if (out.kind === 'advance') return; // the parent swaps this card out
      if (out.kind === 'self') {
        setSelf({ keyPoints: out.keyPoints, reason: out.reason, detail: out.detail, grader: out.grader });
        setPhase('self');
      } else {
        setResult(out.result);
        setSchedule(out.result.next);
        setPhase('feedback');
      }
    } catch (e) {
      setError((e as Error).message);
    }
    setBusy(false);
  }

  async function override(score: number, note: string) {
    if (!result || !onOverride) return;
    setBusy(true);
    setError('');
    try {
      setSchedule(await onOverride(result.attemptId, score));
      setOverridden(note);
    } catch (e) {
      setError((e as Error).message);
    }
    setBusy(false);
  }

  return (
    <section className="question" aria-labelledby="q-prompt">
      <p className="meta">
        {KIND[q.type]}
        {!q.reviewed && <span className="draft">Draft, not reviewed yet</span>}
      </p>
      <h2 id="q-prompt" className="prompt">{q.prompt}</h2>

      {phase === 'answer' && (
        <>
          {q.type === 'mcq' && q.options ? (
            <fieldset className="options">
              <legend className="sr-only">Choose one answer</legend>
              {q.options.map((o, i) => (
                <label key={i} className={`option ${choice === i ? 'picked' : ''}`}>
                  <input type="radio" name="opt" checked={choice === i} onChange={() => setChoice(i)} />
                  <span>{o}</span>
                </label>
              ))}
              <label className={`option unsure ${choice === null ? 'picked' : ''}`}>
                <input type="radio" name="opt" checked={choice === null} onChange={() => setChoice(null)} />
                <span>I don't know</span>
              </label>
            </fieldset>
          ) : (
            <label className="field">
              <span className="sr-only">Your answer</span>
              <textarea rows={7} value={text} onChange={(e) => setText(e.target.value)} placeholder="Write your answer in your own words" />
            </label>
          )}
          <div className="actions">
            <button className="primary" disabled={!canSubmit || busy} onClick={() => send()}>
              {busy ? 'Checking...' : 'Check answer'}
            </button>
          </div>
        </>
      )}

      {phase === 'self' && self && (
        <div aria-live="polite">
          {self.reason === 'error' ? (
            <div className="alert" role="alert">
              <p><strong>The AI grader ({self.grader}) could not grade this answer, so you grade it yourself.</strong></p>
              {self.detail && <p className="detail">Reason: {self.detail}</p>}
              <p>If this keeps happening, check the server terminal and the LLM settings in <code>.env</code>.</p>
              <p><button disabled={busy} onClick={() => send()}>{busy ? 'Trying...' : 'Try the AI grader again'}</button></p>
            </div>
          ) : (
            <p className="note">No AI grader is connected, so you grade this one. Compare your answer with these key points.</p>
          )}
          <p className="note">Compare your answer with these key points.</p>
          <ul className="points">
            {self.keyPoints.map((p, i) => <li key={i}>{p}</li>)}
          </ul>
          <p className="meta">How did you do?</p>
          <div className="actions">
            <button className="primary" disabled={busy} onClick={() => send({ selfScore: 1 })}>I covered them</button>
            <button disabled={busy} onClick={() => send({ selfScore: 0.5 })}>I covered some</button>
            <button disabled={busy} onClick={() => send({ selfScore: 0 })}>I missed them</button>
          </div>
        </div>
      )}

      {phase === 'feedback' && result && (
        <div aria-live="polite">
          <p className={`verdict ${result.score >= 0.9 ? 'good' : result.score >= 0.5 ? 'partial' : 'bad'}`}>{verdict(q, result)}</p>

          {q.type === 'mcq' && q.options && (
            <ul className="options settled">
              {q.options.map((o, i) => (
                <li key={i} className={`option ${i === result.correctIndex ? 'correct' : ''} ${i === choice ? 'chosen' : ''}`}>
                  <span>{o}</span>
                  {i === result.correctIndex && <em> Correct answer</em>}
                  {i === choice && i !== result.correctIndex && <em> Your answer</em>}
                </li>
              ))}
            </ul>
          )}

          {result.keyPoints && (
            <ul className="points">
              {result.keyPoints.map((p, i) => {
                const mark = result.gradedBy === 'ai' ? (result.covered.includes(i) ? 'hit' : 'miss') : '';
                return (
                  <li key={i} className={mark}>
                    {mark === 'hit' && <span className="sr-only">Covered: </span>}
                    {mark === 'miss' && <span className="sr-only">Missed: </span>}
                    {p}
                  </li>
                );
              })}
            </ul>
          )}

          {result.feedback && <p className="note">{result.feedback}</p>}
          {result.explanation && <p className="note">{result.explanation}</p>}
          {result.sourceUrl && (
            <p className="note"><a href={result.sourceUrl} target="_blank" rel="noreferrer">Read the docs for this</a></p>
          )}

          {schedule && <p className="next-due">You'll see this concept again {relativeTime(schedule.dueAt)}.</p>}
          {overridden && <p className="note">{overridden}</p>}

          {result.gradedBy === 'ai' && onOverride && !overridden && (
            <p className="override">
              Think the grade is wrong?{' '}
              {result.score < 1 && <button className="link" disabled={busy} onClick={() => override(1, 'Counted as a full answer.')}>I knew this</button>}
              {result.score < 1 && result.score > 0 && ' '}
              {result.score > 0 && <button className="link" disabled={busy} onClick={() => override(0, 'Counted as missed.')}>Count it as missed</button>}
            </p>
          )}

          <div className="actions">
            <button className="primary" onClick={onNext}>{nextLabel}</button>
          </div>
        </div>
      )}
      {error && <p className="error" role="alert">{error}</p>}
    </section>
  );
}
