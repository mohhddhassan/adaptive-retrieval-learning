import { useEffect, useState } from 'react';
import { api } from './api';
import { courseCredits } from './courseCredits';
import { plural, relativeTime } from './time';
import type { Dashboard, DashConcept, Status } from './types';

const STATUS: Record<Status, string> = { unseen: 'Not started', learning: 'Learning', review: 'In review', lapsed: 'Slipped' };
const SEGMENTS = 8;

function Parts({ concept }: { concept: DashConcept }) {
  const filled = concept.status === 'unseen' ? 0 : Math.max(1, Math.round(concept.strength * SEGMENTS));
  return (
    <span className="parts" role="img" aria-label={`Memory strength ${Math.round(concept.strength * 100)} percent`}>
      {Array.from({ length: SEGMENTS }, (_, i) => <span key={i} className={i < filled ? 'on' : ''} />)}
    </span>
  );
}

interface Props {
  course: string;
  onSession: (concept?: string) => void;
  onPlacement: () => void;
}

export function Home({ course, onSession, onPlacement }: Props) {
  const [dash, setDash] = useState<Dashboard | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    api.dashboard(course).then(setDash).catch((e) => setError(e.message));
  }, [course]);

  if (error) return <p className="error" role="alert">{error}</p>;
  if (!dash) return <p className="muted">Loading...</p>;
  const s = dash.summary;
  const ready = s.dueCount > 0 || s.newAvailable > 0;
  const parts = [
    s.dueCount > 0 ? `${plural(s.dueCount, 'review')} due` : '',
    s.newAvailable > 0 ? `${plural(s.newAvailable, 'new concept')} ready` : '',
  ].filter(Boolean);

  return (
    <div>
      <h1>{courseCredits.get(dash.course.id)?.heading ?? dash.course.title}</h1>
      <div className="day-status">
        <p className="status">{parts.length ? `${parts.join(' and ')}.` : 'Nothing is due right now.'}</p>
        <p className="daily-count" role="status">
          <strong>{s.newToday}</strong> new today
          <span>{s.remainingToday === null ? 'Unlimited' : s.remainingToday === 0 ? 'Limit reached' : `${s.remainingToday} remaining`}</span>
        </p>
      </div>
      <div className="actions">
        <button className="primary" disabled={!ready} onClick={() => onSession()}>Start today's session</button>
        <button onClick={onPlacement}>{s.hasPlacement ? 'Retake the entrance test' : 'Take the entrance test'}</button>
      </div>
      {s.draftQuestionCount > 0 && (
        <p className="banner">
          {plural(s.draftQuestionCount, 'question')} here {s.draftQuestionCount === 1 ? 'is a draft' : 'are drafts'} written from the official docs and not reviewed yet.
          Check the content files, then set <code>reviewed: true</code>.
        </p>
      )}

      {dash.sessions.map((session) => (
        <section key={session.id} className="session">
          <h2>{session.title}</h2>
          <ul className="rows">
            {session.concepts.map((c) => (
              <li key={c.id} className={c.playable ? '' : 'soon'}>
                <div className="what">
                  <span className="name">{c.title}</span>
                  <span className="sub">
                    {!c.playable ? 'Questions coming soon' : c.gated && !c.unlocked && c.status === 'unseen' ? 'Unlocks once every concept above is in review' : STATUS[c.status]}
                    {c.playable && c.status !== 'unseen' && c.dueAt !== null && (
                      c.dueAt <= Date.now() ? <span className="due"> Due now</span> : `, due ${relativeTime(c.dueAt)}`
                    )}
                  </span>
                </div>
                {c.playable && <Parts concept={c} />}
                {c.playable && (
                  <button onClick={() => onSession(c.id)} className="small">
                    {c.status === 'unseen' ? (c.unlocked ? 'Start' : 'Study anyway') : 'Practice'}
                  </button>
                )}
              </li>
            ))}
          </ul>
        </section>
      ))}
      {s.graderError && (
        <p className="alert" role="alert">
          The AI grader ({s.llm}) is not working: {s.graderError}. Written answers will be self-graded until it is fixed. Check <code>.env</code> and restart the server.
        </p>
      )}
      <p className="foot">
        {s.playableCount} of {s.totalCount} concepts have questions. Free-text grader: {s.llm === 'none' ? 'none, you self-grade' : s.llm}.
      </p>
    </div>
  );
}
