import path from 'node:path';
import { findFile, formatConcept, markReviewed, reviewStatus } from '../src/review';

const dir = path.resolve(import.meta.dir, '../../courses');
const [cmd = 'status', concept] = process.argv.slice(2);

try {
  if (cmd === 'status') {
    const rows = reviewStatus(dir);
    for (const r of rows) {
      const done = r.questions - r.unreviewedQuestions;
      const flag = r.unreviewedQuestions === 0 && !r.learnUnreviewed ? 'done ' : 'TODO ';
      console.log(`${flag} ${r.concept.padEnd(44)} questions ${done}/${r.questions}${r.learnUnreviewed ? '  learn step unreviewed' : ''}`);
    }
    const left = rows.reduce((n, r) => n + r.unreviewedQuestions, 0);
    const total = rows.reduce((n, r) => n + r.questions, 0);
    const lessons = rows.filter((r) => r.hasLesson).length;
    const lessonsLeft = rows.filter((r) => r.learnUnreviewed).length;
    const mcqs = rows.reduce((n, r) => n + r.mcqs, 0);
    const longest = rows.reduce((n, r) => n + r.longestCorrect, 0);
    console.log(`\nReview note: the correct option is uniquely longest in ${longest} of ${mcqs} multiple-choice questions.`);
    console.log(`Reviewed ${total - left}/${total} questions and ${lessons - lessonsLeft}/${lessons} lessons across ${rows.length} concepts.`);
  } else if (cmd === 'show' && concept) {
    console.log(formatConcept(findFile(dir, concept)));
  } else if (cmd === 'mark' && concept) {
    const n = markReviewed(findFile(dir, concept));
    console.log(`Marked ${n} items in ${concept} as reviewed. Restart the server to pick it up.`);
  } else {
    console.log('Usage:\n  bun run review                 show review progress\n  bun run review show <concept>  print a concept to read against its docs page\n  bun run review mark <concept>  mark everything in ONE concept as reviewed, after you have checked it');
  }
} catch (e) {
  console.error((e as Error).message);
  process.exit(1);
}
