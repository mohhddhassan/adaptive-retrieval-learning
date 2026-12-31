import type {
  AnswerResult, DailyLimit, Dashboard, Preferences, NextItem, PlacementStart, PlacementStep, SelfGradeNeeded, Submit, NextSchedule,
} from './types';

// A single local user for now. The server already keys all progress by user id.
const USER = 'local';

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, { ...init, headers: { 'content-type': 'application/json', 'x-user-id': USER } });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error((body as { error?: string }).error ?? `Request failed (${res.status})`);
  return body as T;
}
const post = (body: unknown): RequestInit => ({ method: 'POST', body: JSON.stringify(body) });

export const api = {
  courses: () => call<{ id: string; title: string }[]>('/api/courses'),
  preferences: () => call<Preferences>('/api/preferences'),
  savePreferences: (body: DailyLimit | { reset: true }) =>
    call<Preferences>('/api/preferences', { method: 'PUT', body: JSON.stringify(body) }),
  dashboard: (course: string) => call<Dashboard>(`/api/courses/${encodeURIComponent(course)}/dashboard`),
  next: (course: string, concept?: string) =>
    call<NextItem>(`/api/session/next?course=${encodeURIComponent(course)}${concept ? `&concept=${encodeURIComponent(concept)}` : ''}`),
  answer: (body: Submit & { conceptId: string; questionId: string; responseMs: number }) =>
    call<AnswerResult | SelfGradeNeeded>('/api/session/answer', post(body)),
  override: (attemptId: number, score: number) =>
    call<{ next: NextSchedule }>(`/api/attempts/${attemptId}/override`, post({ score })),
  placementStart: (courseId: string, level: 'beginner' | 'some') =>
    call<PlacementStart>('/api/placement/start', post({ courseId, level })),
  placementAnswer: (body: Submit & { runId: number; questionId: string; responseMs: number }) =>
    call<PlacementStep | SelfGradeNeeded>('/api/placement/answer', post(body)),
};
