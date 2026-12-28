import { useState } from 'react';
import { api } from './api';
import { QuestionCard, type Outcome } from './QuestionCard';
import type { PlacementLevel, PlacementResultRow, PublicQuestion, Submit } from './types';

const LABEL: Record<PlacementLevel, string> = { known: 'Known', shaky: 'Shaky', unknown: 'To learn' };

interface Props { course: string; onExit: () => void }

export function Placement({ course, onExit }: Props) {
  const [stage, setStage] = useState<'choose' | 'running' | 'result'>('choose');
  const [runId, setRunId] = useState(0);
  const [question, setQuestion] = useState<PublicQuestion | null>(null);
  const [answered, setAnswered] = useState(0);
  const [result, setResult] = useState<PlacementResultRow[]>([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  async function start(level: 'beginner' | 'some') {
    setBusy(true);
    setError('');
    try {
      const s = await api.placementStart(course, level);
      setRunId(s.runId);
      if (s.done) {
        setResult([]);
        setStage('result');
      } else {
        setQuestion(s.question);
        setAnswered(0);
        setStage('running');
      }
    } catch (e) {
      setError((e as Error).message);
    }
    setBusy(false);
  }

  const submit = async (payload: Submit, responseMs: number): Promise<Outcome> => {
    if (!question) throw new Error('No question');
    const res = await api.placementAnswer({ ...payload, runId, questionId: question.id, responseMs });
    if ('needsSelfGrade' in res) return { kind: 'self', keyPoints: res.keyPoints, sourceUrl: res.sourceUrl, reason: res.reason, detail: res.detail, grader: res.grader };
    if (res.done) {
      setResult(res.result);
      setStage('result');
    } else {
      setQuestion(res.question);
      setAnswered(res.answered);
    }
    return { kind: 'advance' };
  };

  if (stage === 'choose') {
    return (
      <section>
        <h2>Entrance test</h2>
        <p className="reading">Tell us where you're starting from. The test places you so you don't repeat what you already know.</p>
        <div className="choices">
          <button className="choice" disabled={busy} onClick={() => start('beginner')}>
            <strong>I'm new to this subject</strong>
            <span>Skip the test and begin at the first concept.</span>
          </button>
          <button className="choice" disabled={busy} onClick={() => start('some')}>
            <strong>I know some of it</strong>
            <span>A short adaptive quiz. Pick "I don't know" when you're unsure, because guessing skews the result.</span>
          </button>
        </div>
        {error && <p className="error" role="alert">{error}</p>}
        <button className="link" onClick={onExit}>Cancel</button>
      </section>
    );
  }

  if (stage === 'running' && question) {
    return (
      <div>
        <header className="crumb"><span>Entrance test, question {answered + 1}</span></header>
        <QuestionCard key={question.id} question={question} onSubmit={submit} />
      </div>
    );
  }

  const sessions = [...new Set(result.map((r) => r.sessionTitle))];
  return (
    <section>
      <h2>{result.length ? 'Your starting point' : 'Starting from the beginning'}</h2>
      {result.length === 0 && <p className="reading">You'll begin at the first concept. You can retake the entrance test any time.</p>}
      {sessions.map((s) => (
        <div key={s} className="placed">
          <h3>{s}</h3>
          <ul className="rows">
            {result.filter((r) => r.sessionTitle === s).map((r) => (
              <li key={r.conceptId}><span>{r.title}</span><span className={`level ${r.level}`}>{LABEL[r.level]}</span></li>
            ))}
          </ul>
        </div>
      ))}
      {result.length > 0 && <p className="note">Known concepts come back for review in a few days. Shaky ones are due right away.</p>}
      <div className="actions"><button className="primary" onClick={onExit}>Go to the map</button></div>
    </section>
  );
}
