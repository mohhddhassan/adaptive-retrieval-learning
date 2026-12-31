import { useEffect, useState } from 'react';
import logo from '../../assets/brand/arl-logo.svg';
import logoDark from '../../assets/brand/arl-logo-dark.svg';
import { api } from './api';
import { courseCredits } from './courseCredits';
import { Home } from './Home';
import { Placement } from './Placement';
import { Settings } from './Preferences';
import { Session } from './Session';

type View = { name: 'home' } | { name: 'placement' } | { name: 'session'; concept?: string; key: number };

export default function App() {
  const [course, setCourse] = useState<string | null>(null);
  const [error, setError] = useState('');
  const [view, setView] = useState<View>({ name: 'home' });
  const [bump, setBump] = useState(0);

  useEffect(() => {
    api.courses().then((c) => (c.length ? setCourse(c[0].id) : setError('No courses found. Add one under courses/.'))).catch((e) => setError(e.message));
  }, []);

  const home = () => setView({ name: 'home' });

  return (
    <div className="shell">
      <header className="top">
        <button className="brand" type="button" onClick={home} aria-label="ARL home">
          <picture>
            <source media="(prefers-color-scheme: dark)" srcSet={logoDark} />
            <img src={logo} alt="ARL" width="112" height="46" />
          </picture>
        </button>
        <span className="tagline">Adaptive Retrieval Learning</span>
        {course && view.name === 'home' && <Settings onSaved={() => setBump((b) => b + 1)} />}
      </header>
      <main>
        {error && <p className="error" role="alert">{error}</p>}
        {course && view.name === 'home' && (
          <Home
            key={bump}
            course={course}
            onSession={(concept) => { setBump((b) => b + 1); setView({ name: 'session', concept, key: Date.now() }); }}
            onPlacement={() => setView({ name: 'placement' })}
          />
        )}
        {course && view.name === 'placement' && <Placement course={course} onExit={home} />}
        {course && view.name === 'session' && <Session key={view.key} course={course} concept={view.concept} onExit={home} />}
      </main>
      {course && courseCredits.get(course)?.footer}
    </div>
  );
}
