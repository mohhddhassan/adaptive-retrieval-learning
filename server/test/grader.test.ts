import { describe, expect, test } from 'bun:test';
import { gradeFreeText, gradeMcq, gradeSelf, type Gradable } from '../src/grader';
import type { LLM } from '../src/llm';

const mcq: Gradable = { type: 'mcq', prompt: 'p', options: ['a', 'b', 'c'], answer: 1, keyPoints: null, explanation: null };
const free: Gradable = { type: 'free_text', prompt: 'p', options: null, answer: null, keyPoints: ['one', 'two', 'three', 'four'], explanation: null };
const fake = (reply: string | Error): LLM => ({
  name: 'fake',
  completeJson: async () => {
    if (reply instanceof Error) throw reply;
    return reply;
  },
});

describe('mcq', () => {
  test('right, wrong and "I don\'t know"', () => {
    expect(gradeMcq(mcq, 1).score).toBe(1);
    expect(gradeMcq(mcq, 0).score).toBe(0);
    const unsure = gradeMcq(mcq, null);
    expect(unsure.score).toBe(0);
    expect(unsure.unsure).toBe(true);
  });
});

describe('free text', () => {
  test('score is the share of key points the AI says are covered', async () => {
    const r = await gradeFreeText(free, 'some answer', fake('{"covered":[1,3],"feedback":"ok"}'));
    expect('needsSelfGrade' in r).toBe(false);
    if (!('needsSelfGrade' in r)) {
      expect(r.score).toBe(0.5);
      expect(r.covered).toEqual([0, 2]);
      expect(r.missed).toEqual([1, 3]);
      expect(r.gradedBy).toBe('ai');
    }
  });

  test('ignores out-of-range or repeated points and tolerates code fences', async () => {
    const r = await gradeFreeText(free, 'answer', fake('```json\n{"covered":[1,1,9,0,"2"],"feedback":"x"}\n```'));
    if ('needsSelfGrade' in r) throw new Error('unexpected');
    expect(r.covered).toEqual([0, 1]);
  });

  test('falls back to self-grading when there is no LLM, or the LLM fails or returns junk', async () => {
    expect(await gradeFreeText(free, 'answer', null)).toEqual({ needsSelfGrade: true, reason: 'no_grader' });
    expect(await gradeFreeText(free, 'answer', fake(new Error('boom')))).toEqual({ needsSelfGrade: true, reason: 'error', detail: 'boom' });
    expect(await gradeFreeText(free, 'answer', fake('not json'))).toEqual({ needsSelfGrade: true, reason: 'error', detail: 'The AI reply was not valid JSON' });
  });

  test('a blank answer scores zero without calling the LLM', async () => {
    const r = await gradeFreeText(free, '  ', fake(new Error('should not be called')));
    if ('needsSelfGrade' in r) throw new Error('unexpected');
    expect(r.score).toBe(0);
  });

  test('self grades snap to 0, 0.5 or 1', () => {
    expect(gradeSelf(free, 1).score).toBe(1);
    expect(gradeSelf(free, 0.5).score).toBe(0.5);
    expect(gradeSelf(free, 0).score).toBe(0);
  });
});
