import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import App from '../src/App';
import { api } from '../src/api';
import { QuestionCard, type Outcome } from '../src/QuestionCard';
import { plural, relativeTime } from '../src/time';
import type { AnswerResult, PublicQuestion } from '../src/types';
import { newUser } from './setup';

beforeEach(() => newUser());

const mcq: PublicQuestion = { id: 'c.q1', conceptId: 'c', type: 'mcq', difficulty: 1, prompt: 'Pick one', options: ['A', 'B', 'C'], reviewed: true };
const written: PublicQuestion = { id: 'c.q2', conceptId: 'c', type: 'free_text', difficulty: 2, prompt: 'Explain it', options: null, reviewed: false };
const result = (over: Partial<AnswerResult> = {}): AnswerResult => ({
  attemptId: 7, score: 0.5, grade: 'hard', gradedBy: 'ai', canOverride: true, unsure: false, covered: [0], missed: [1],
  feedback: 'You got the first point.', keyPoints: ['First point', 'Second point'], correctIndex: null, explanation: null,
  sourceUrl: 'https://clickhouse.com/docs/x', next: { state: 'learning', dueAt: Date.now() + 86_400_000, intervalDays: 1 }, ...over,
});

describe('the app against a real server', () => {
  test('the ARL logo returns to the course map from a lesson', async () => {
    const user = userEvent.setup();
    render(<App />);
    await user.click(await screen.findByRole('button', { name: "Start today's session" }));
    expect(await screen.findByRole('heading', { name: 'Understanding analytical databases and ClickHouse' })).toBeInTheDocument();
    const home = screen.getByRole('button', { name: 'ARL home' });
    expect(within(home).getByRole('img', { name: 'ARL' })).toHaveAttribute('src');
    await user.click(home);
    expect(await screen.findByRole('heading', { name: 'ClickHouse® database' })).toBeInTheDocument();
  });

  test('the course credits and trademark are available on the map and in a lesson', async () => {
    const user = userEvent.setup();
    render(<App />);
    const footer = await screen.findByRole('contentinfo');
    expect(footer).toHaveTextContent('ClickHouse is a registered trademark of ClickHouse, Inc.');
    await user.click(within(footer).getByText('Course sources and credits'));
    const links = [
      ['ClickHouse documentation', 'https://clickhouse.com/docs'],
      ['CC BY-NC-SA 4.0', 'https://creativecommons.org/licenses/by-nc-sa/4.0/'],
      ["Altinity's training outline", 'https://altinity.com/clickhouse-training/'],
      ['https://clickhouse.com/', 'https://clickhouse.com/'],
    ];
    for (const [name, href] of links) {
      const link = within(footer).getByRole('link', { name });
      expect(link).toBeVisible();
      expect(link).toHaveAttribute('href', href);
    }
    await user.click(await screen.findByRole('button', { name: "Start today's session" }));
    await screen.findByRole('heading', { name: 'Understanding analytical databases and ClickHouse' });
    expect(screen.getByRole('contentinfo')).toHaveTextContent('ClickHouse is a registered trademark');
  });

  test('another subject keeps its own name without the ClickHouse notice', async () => {
    const course = { id: 'algebra', title: 'Algebra' };
    const dashboard = await api.dashboard('clickhouse');
    const courses = vi.spyOn(api, 'courses').mockResolvedValueOnce([course]);
    const map = vi.spyOn(api, 'dashboard').mockResolvedValueOnce({ ...dashboard, course, sessions: [] });
    try {
      render(<App />);
      expect(await screen.findByRole('heading', { name: 'Algebra' })).toBeInTheDocument();
      expect(screen.queryByText(/registered trademark/)).not.toBeInTheDocument();
    } finally {
      courses.mockRestore();
      map.mockRestore();
    }
  });

  test('home shows the reviewed map and the locked scenario capstone without a draft warning', async () => {
    render(<App />);
    expect(await screen.findByRole('heading', { name: 'ClickHouse® database' })).toBeInTheDocument();
    expect(screen.getByText(/1 new concept ready/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: "Start today's session" })).toBeEnabled();
    expect(screen.queryByText(/not reviewed yet/)).not.toBeInTheDocument();
    for (const name of ['Database Fundamentals', 'Data Storage and Lifecycle', 'Distributed Architecture', 'Performance and Troubleshooting', 'Operations and Reliability', 'Practical Scenarios']) {
      expect(screen.getByRole('heading', { name })).toBeInTheDocument();
    }
    expect(screen.getAllByText('Unlocks once every concept above is in review').length).toBeGreaterThan(0);
    expect(screen.queryByText('Questions coming soon')).not.toBeInTheDocument(); // all 31 concepts have content
    expect(screen.getByText(/31 of 31 concepts have questions/)).toBeInTheDocument();
  });

  test('the map warns when a course preview includes draft questions', async () => {
    const dashboard = await api.dashboard('clickhouse');
    const map = vi.spyOn(api, 'dashboard').mockResolvedValueOnce({
      ...dashboard, summary: { ...dashboard.summary, draftQuestionCount: 2 },
    });
    try {
      render(<App />);
      expect(await screen.findByText(/2 questions here are drafts/)).toBeVisible();
    } finally {
      map.mockRestore();
    }
  });

  test('a full session step: learn, answer, feedback, schedule, next concept', async () => {
    const user = userEvent.setup();
    render(<App />);
    await user.click(await screen.findByRole('button', { name: "Start today's session" }));
    expect(await screen.findByRole('heading', { name: 'Understanding analytical databases and ClickHouse' })).toBeInTheDocument();
    expect(screen.getByText(/column-oriented SQL database for online analytical processing/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /get-started\/about\/intro/ })).toHaveAttribute('href', expect.stringContaining('clickhouse.com/docs'));
    await user.click(screen.getByRole('button', { name: 'Start the question' }));
    const radios = await screen.findAllByRole('radio');
    expect(screen.queryByText(/not reviewed yet/)).not.toBeInTheDocument();
    expect(radios.length).toBe(5); // four options plus "I don't know"
    expect(screen.getByRole('button', { name: 'Check answer' })).toBeDisabled();
    await user.click(screen.getByRole('radio', { name: 'Column-oriented storage for analytical workloads' }));
    await user.click(screen.getByRole('button', { name: 'Check answer' }));
    expect(await screen.findByText('Correct')).toBeInTheDocument();
    expect(screen.getByText(/You'll see this concept again/)).toBeInTheDocument();
    expect(screen.getByText(/Correct answer/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Next' }));
    expect(await screen.findByRole('heading', { name: 'Connecting to ClickHouse and running your first queries' })).toBeInTheDocument();
  });

  test('"I don\'t know" is accepted and explained kindly', async () => {
    const user = userEvent.setup();
    render(<App />);
    await user.click(await screen.findByRole('button', { name: "Start today's session" }));
    await user.click(await screen.findByRole('button', { name: 'Start the question' }));
    await user.click(await screen.findByRole('radio', { name: "I don't know" }));
    await user.click(screen.getByRole('button', { name: 'Check answer' }));
    expect(await screen.findByText('No problem, now you know')).toBeInTheDocument();
  });

  test('the entrance test: "I\'m new" skips it, and the map then offers a retake', async () => {
    const user = userEvent.setup();
    render(<App />);
    await user.click(await screen.findByRole('button', { name: 'Take the entrance test' }));
    expect(await screen.findByRole('heading', { name: 'Entrance test' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /I'm new to this subject/ }));
    expect(await screen.findByRole('heading', { name: 'Starting from the beginning' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Go to the map' }));
    expect(await screen.findByRole('button', { name: 'Retake the entrance test' })).toBeInTheDocument();
  });

  test('the entrance test: saying "I don\'t know" throughout places everything as "To learn"', async () => {
    const user = userEvent.setup();
    render(<App />);
    await user.click(await screen.findByRole('button', { name: 'Take the entrance test' }));
    await user.click(await screen.findByRole('button', { name: /I know some of it/ }));
    for (let i = 0; i < 30; i++) {
      const idk = await screen.findByRole('radio', { name: "I don't know" }).catch(() => null);
      if (!idk) break;
      await user.click(idk);
      await user.click(screen.getByRole('button', { name: 'Check answer' }));
      await waitFor(() => expect(screen.queryByText('Checking...')).not.toBeInTheDocument());
      if (screen.queryByRole('heading', { name: 'Your starting point' })) break;
    }
    expect(await screen.findByRole('heading', { name: 'Your starting point' })).toBeInTheDocument();
    expect(screen.getAllByText('To learn').length).toBeGreaterThan(10);
    expect(screen.queryByText('Practical Scenarios')).not.toBeInTheDocument(); // scenarios are not placed
  });

  test('"Study anyway" opens a locked scenario directly, with no learn step', async () => {
    const user = userEvent.setup();
    render(<App />);
    const row = (await screen.findByText('Diagnosing excessive part creation')).closest('li')!;
    await user.click(within(row).getByRole('button', { name: 'Study anyway' }));
    expect(await screen.findByText(/Diagnosing excessive part creation/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Start the question' })).not.toBeInTheDocument();
    expect(await screen.findByText('Multiple choice')).toBeInTheDocument();
  });
});

describe('QuestionCard', () => {
  test('self-grading: shows key points, then the three honest buttons, then the schedule', async () => {
    const user = userEvent.setup();
    const onSubmit = vi
      .fn<(...a: any[]) => Promise<Outcome>>()
      .mockResolvedValueOnce({ kind: 'self', keyPoints: ['First point', 'Second point'], sourceUrl: null, reason: 'no_grader', detail: null, grader: 'none' })
      .mockResolvedValueOnce({ kind: 'graded', result: result({ gradedBy: 'self', score: 1, covered: [], missed: [0, 1] }) });
    render(<QuestionCard question={written} onSubmit={onSubmit} onNext={() => {}} />);
    expect(screen.getByText('Draft, not reviewed yet')).toBeInTheDocument();
    await user.type(screen.getByRole('textbox'), 'my answer');
    await user.click(screen.getByRole('button', { name: 'Check answer' }));
    expect(await screen.findByText('First point')).toBeInTheDocument();
    expect(screen.getByText(/you grade this one/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'I covered them' }));
    expect(onSubmit).toHaveBeenLastCalledWith({ text: 'my answer', selfScore: 1 }, expect.any(Number));
    expect(await screen.findByText('Full marks')).toBeInTheDocument();
  });

  test('when the AI grader fails, the learner is told why and where to look, not that none is connected', async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn<(...a: any[]) => Promise<Outcome>>().mockResolvedValueOnce({
      kind: 'self', keyPoints: ['First point'], sourceUrl: null, reason: 'error',
      detail: 'Gemini says the model is overloaded right now. This is usually temporary; try again in a moment.', grader: 'gemini:gemini-3.5-flash',
    });
    render(<QuestionCard question={written} onSubmit={onSubmit} />);
    await user.type(screen.getByRole('textbox'), 'my answer');
    await user.click(screen.getByRole('button', { name: 'Check answer' }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('gemini:gemini-3.5-flash');
    expect(alert).toHaveTextContent('overloaded right now');
    expect(alert).toHaveTextContent('.env');
    expect(screen.queryByText(/No AI grader is connected/)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'I covered them' })).toBeInTheDocument();
  });

  test('"Try the AI grader again" resubmits the same answer and shows the AI result when it recovers', async () => {
    const user = userEvent.setup();
    const onSubmit = vi
      .fn<(...a: any[]) => Promise<Outcome>>()
      .mockResolvedValueOnce({ kind: 'self', keyPoints: ['First point'], sourceUrl: null, reason: 'error', detail: 'Gemini says the model is overloaded right now.', grader: 'gemini:x' })
      .mockResolvedValueOnce({ kind: 'graded', result: result() });
    render(<QuestionCard question={written} onSubmit={onSubmit} onNext={() => {}} />);
    await user.type(screen.getByRole('textbox'), 'my answer');
    await user.click(screen.getByRole('button', { name: 'Check answer' }));
    await user.click(await screen.findByRole('button', { name: 'Try the AI grader again' }));
    expect(await screen.findByText('Partly there')).toBeInTheDocument();
    expect(onSubmit).toHaveBeenCalledTimes(2);
    expect(onSubmit.mock.calls[1][0]).toEqual({ text: 'my answer' }); // no self score: it asks the AI again
  });

  test('AI grading: marks covered and missed key points for screen readers and offers overrides', async () => {
    const user = userEvent.setup();
    const onOverride = vi.fn().mockResolvedValue({ state: 'review', dueAt: Date.now() + 6 * 86_400_000, intervalDays: 6 });
    render(
      <QuestionCard
        question={written}
        onSubmit={async () => ({ kind: 'graded', result: result() })}
        onOverride={onOverride}
        onNext={() => {}}
      />,
    );
    await user.type(screen.getByRole('textbox'), 'my answer');
    await user.click(screen.getByRole('button', { name: 'Check answer' }));
    expect(await screen.findByText('Partly there')).toBeInTheDocument();
    expect(screen.getByText(/Covered:/)).toBeInTheDocument();
    expect(screen.getByText(/Missed:/)).toBeInTheDocument();
    expect(screen.getByText('You got the first point.')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'I knew this' }));
    expect(onOverride).toHaveBeenCalledWith(7, 1);
    expect(await screen.findByText('Counted as a full answer.')).toBeInTheDocument();
    expect(screen.getByText(/in 6 days/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'I knew this' })).not.toBeInTheDocument();
  });

  test('errors from the server are shown and the card stays usable', async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn<(...a: any[]) => Promise<Outcome>>().mockRejectedValueOnce(new Error('Server is down')).mockResolvedValueOnce({ kind: 'graded', result: result({ gradedBy: 'auto', score: 1, keyPoints: null, correctIndex: 1 }) });
    render(<QuestionCard question={mcq} onSubmit={onSubmit} onNext={() => {}} />);
    await user.click(screen.getByRole('radio', { name: 'B' }));
    await user.click(screen.getByRole('button', { name: 'Check answer' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Server is down');
    await user.click(screen.getByRole('button', { name: 'Check answer' }));
    expect(await screen.findByText('Correct')).toBeInTheDocument();
  });

  test('a written answer cannot be submitted empty', async () => {
    render(<QuestionCard question={written} onSubmit={async () => ({ kind: 'advance' })} />);
    expect(screen.getByRole('button', { name: 'Check answer' })).toBeDisabled();
  });
});

describe('helpers', () => {
  test('relativeTime', () => {
    const now = 1_000_000_000;
    expect(relativeTime(now - 5, now)).toBe('now');
    expect(relativeTime(now + 10 * 60_000, now)).toBe('in 10 min');
    expect(relativeTime(now + 3 * 3_600_000, now)).toBe('in 3 hours');
    expect(relativeTime(now + 5 * 86_400_000, now)).toBe('in 5 days');
  });
  test('plural', () => {
    expect(plural(1, 'review')).toBe('1 review');
    expect(plural(3, 'review')).toBe('3 reviews');
    expect(plural(2, 'more review')).toBe('2 more reviews');
  });
});
