import { useEffect, useRef, useState, type FormEvent } from 'react';
import { api } from './api';
import type { Preferences } from './types';

export function Settings({ onSaved }: { onSaved: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [open, setOpen] = useState(false);
  const [saving, setSaving] = useState(false);

  function close(saved = false) {
    dialog.current?.close();
    setOpen(false);
    if (saved) onSaved();
  }

  return (
    <>
      <button type="button" className="settings small" aria-haspopup="dialog"
        onClick={() => { setOpen(true); dialog.current?.showModal(); }}>
        <svg width="18" height="18" viewBox="0 0 24 24" stroke="currentColor" fill="none" strokeWidth="1.8" strokeLinecap="round" aria-hidden="true">
          <path d="M3 7h3m6 0h9M3 17h9m6 0h3" />
          <circle cx="9" cy="7" r="3" /><circle cx="15" cy="17" r="3" />
        </svg>
        Settings
      </button>
      <dialog ref={dialog} className="preferences" aria-labelledby="prefs-title"
        onCancel={(event) => { event.preventDefault(); if (!saving) close(); }}>
        <h2 id="prefs-title">Learning preferences</h2>
        {open && <PreferenceForm close={close} saving={saving} setSaving={setSaving} />}
      </dialog>
    </>
  );
}

interface FormProps {
  close: (saved?: boolean) => void;
  saving: boolean;
  setSaving: (value: boolean) => void;
}

function PreferenceForm({ close, saving, setSaving }: FormProps) {
  const [original, setOriginal] = useState<Preferences | null>(null);
  const [enabled, setEnabled] = useState(true);
  const [limit, setLimit] = useState('');
  const [reset, setReset] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    let active = true;
    api.preferences().then((data) => {
      if (!active) return;
      setOriginal(data);
      setEnabled(data.dailyLimitEnabled);
      setLimit(String(data.dailyNewCap));
    }).catch((e) => { if (active) setError(e.message); });
    return () => { active = false; };
  }, []);

  const valid = /^\d+$/.test(limit) && Number.isSafeInteger(Number(limit));
  const invalid = enabled && !valid;
  const changed = reset || enabled !== original?.dailyLimitEnabled || (valid && Number(limit) !== original?.dailyNewCap);
  const remaining = !enabled ? 'Unlimited' : invalid ? 'Unknown' : Math.max(0, Number(limit) - (original?.newToday ?? 0));

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!original || invalid || !changed || saving) return;
    setSaving(true);
    setError('');
    try {
      await api.savePreferences(reset ? { reset: true } : {
        dailyLimitEnabled: enabled, dailyNewCap: valid ? Number(limit) : original.dailyNewCap,
      });
      close(true);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <form onSubmit={save} noValidate>
      {!original && !error && <p role="status">Loading preferences...</p>}
      {original && (
        <>
          <p className="note">This setting applies across all courses. Due reviews and manual study are always available.</p>
          <label className="pref-row">
            Limit new concepts per day
            <input type="checkbox" role="switch" checked={enabled} disabled={saving}
              onChange={(e) => { setEnabled(e.target.checked); setReset(false); }} />
          </label>
          <label className="pref-row">
            Daily limit
            <input type="number" inputMode="numeric" min="0" step="1" value={limit} aria-invalid={invalid}
              disabled={!enabled || saving} aria-describedby="limit-help"
              onChange={(e) => { setLimit(e.target.value); setReset(false); }} />
          </label>
          <p className={invalid ? 'error' : 'note'} id="limit-help">
            {invalid ? 'Enter a whole number of zero or more.'
              : reset ? `Save to use the installation default (${original.defaultDailyNewCap}).`
              : enabled ? 'Set the limit to 0 to pause new concepts in automatic sessions.'
              : 'New concepts are unlimited. Your saved limit will be available when you turn it back on.'}
          </p>
          <dl className="daily-preview" aria-live="polite">
            <div><dt>New today</dt><dd>{original.newToday}</dd></div>
            <div><dt>Remaining today</dt><dd>{remaining}</dd></div>
          </dl>
        </>
      )}
      {error && <p role="alert" className="error">{error}</p>}
      <div className="actions">
        {original && (
          <button className="link" type="button" disabled={saving} onClick={() => {
            setLimit(String(original.defaultDailyNewCap));
            setEnabled(true);
            setReset(true);
            setError('');
          }}>Restore defaults</button>
        )}
        <button type="button" disabled={saving} onClick={() => close()}>Cancel</button>
        <button className="primary" type="submit" disabled={!original || saving || invalid || !changed}>
          {saving ? 'Saving...' : 'Save changes'}
        </button>
      </div>
    </form>
  );
}
