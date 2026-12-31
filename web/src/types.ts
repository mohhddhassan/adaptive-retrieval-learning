export type QType = 'mcq' | 'free_text' | 'application';
export type Status = 'unseen' | 'learning' | 'review' | 'lapsed';

export interface PublicQuestion {
  id: string; conceptId: string; type: QType; difficulty: number; prompt: string;
  options: string[] | null; reviewed: boolean;
}
export interface ConceptInfo { id: string; title: string; sessionTitle: string; topicTitle: string }
export interface DashConcept extends ConceptInfo {
  playable: boolean; unlocked: boolean; gated: boolean; status: Status; dueAt: number | null; strength: number;
  intervalDays: number; questionCount: number; draftCount: number;
}
export interface DailyLimit { dailyLimitEnabled: boolean; dailyNewCap: number }
interface Allowance extends DailyLimit { newToday: number; remainingToday: number | null }
export interface Preferences extends Allowance { defaultDailyNewCap: number }

export interface Dashboard {
  course: { id: string; title: string };
  summary: Allowance & {
    dueCount: number; newAvailable: number; playableCount: number;
    totalCount: number; hasPlacement: boolean; draftQuestionCount: number; llm: string; graderError: string | null;
  };
  sessions: { id: string; title: string; concepts: DashConcept[] }[];
}

export interface Learn { summary: string; sourceUrls: string[]; reviewed: boolean }
export type NextItem =
  | { kind: 'review'; concept: ConceptInfo; question: PublicQuestion; remainingDue: number }
  | { kind: 'new'; concept: ConceptInfo; learn: Learn | null; question: PublicQuestion }
  | { kind: 'done'; nextDueAt: number | null; capReached: boolean; nothingToStart: boolean };

export interface Submit { choice?: number | null; text?: string; selfScore?: number }
export interface SelfGradeNeeded {
  needsSelfGrade: true; reason: 'no_grader' | 'error'; detail: string | null; grader: string; keyPoints: string[]; sourceUrl: string | null;
}
export interface NextSchedule { state: string; dueAt: number; intervalDays: number }
export interface AnswerResult {
  attemptId: number; score: number; grade: string; gradedBy: 'auto' | 'ai' | 'self'; canOverride: boolean;
  unsure: boolean; covered: number[]; missed: number[]; feedback: string; keyPoints: string[] | null;
  correctIndex: number | null; explanation: string | null; sourceUrl: string | null; next: NextSchedule;
}

export type PlacementLevel = 'known' | 'shaky' | 'unknown';
export interface PlacementResultRow { conceptId: string; level: PlacementLevel; title: string; sessionTitle: string }
export type PlacementStart =
  | { runId: number; done: true; result: [] }
  | { runId: number; done: false; answered: number; question: PublicQuestion };
export type PlacementStep =
  | { done: false; answered: number; question: PublicQuestion }
  | { done: true; result: PlacementResultRow[] };
