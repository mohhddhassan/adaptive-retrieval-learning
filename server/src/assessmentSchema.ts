import type { Database } from 'bun:sqlite';

/** Schema version 2 supports both assessment formats. Existing section estimates
 * remain in their original JSON and are never converted to direct evidence. */
export function addAssessmentStorage(db: Database) {
  db.exec(`
    ALTER TABLE placement_runs ADD COLUMN assessment_version INTEGER NOT NULL DEFAULT 1
      CHECK (assessment_version IN (1, 2));
    ALTER TABLE placement_runs ADD COLUMN mode TEXT NOT NULL DEFAULT 'legacy'
      CHECK (mode IN ('legacy', 'beginner', 'quick', 'full'));
    ALTER TABLE placement_runs ADD COLUMN status TEXT NOT NULL DEFAULT 'in_progress'
      CHECK (status IN ('in_progress', 'paused', 'completed', 'skipped', 'abandoned'));
    ALTER TABLE placement_runs ADD COLUMN current_round INTEGER
      CHECK (current_round IS NULL OR (typeof(current_round) = 'integer' AND current_round > 0));
    ALTER TABLE placement_runs ADD COLUMN updated_at INTEGER;

    UPDATE placement_runs SET
      status = CASE
        WHEN finished_at IS NULL THEN 'in_progress'
        WHEN state = '{}' AND result = '[]' THEN 'skipped'
        ELSE 'completed' END,
      updated_at = coalesce(finished_at, started_at);

    ALTER TABLE attempts ADD COLUMN placement_run_id INTEGER REFERENCES placement_runs(id);
    ALTER TABLE attempts ADD COLUMN placement_step TEXT CHECK (
      (placement_run_id IS NULL AND placement_step IS NULL) OR
      (placement_run_id IS NOT NULL AND context = 'placement' AND placement_step IS NOT NULL
        AND placement_step IN ('probe', 'confirmation', 'follow_up'))
    );

    CREATE UNIQUE INDEX idx_placement_step ON attempts(placement_run_id, concept_id, placement_step)
      WHERE placement_run_id IS NOT NULL;
    CREATE INDEX idx_placement_history ON placement_runs(user_id, course_id, started_at);

    CREATE TABLE placement_results (
      run_id INTEGER NOT NULL REFERENCES placement_runs(id),
      concept_id TEXT NOT NULL,
      round_number INTEGER NOT NULL CHECK (typeof(round_number) = 'integer' AND round_number > 0),
      level TEXT NOT NULL CHECK (level IN ('known', 'familiar', 'shaky', 'unknown')),
      assessed_at INTEGER NOT NULL,
      follow_up_at INTEGER CHECK (follow_up_at IS NULL OR (level = 'familiar' AND follow_up_at >= assessed_at)),
      PRIMARY KEY (run_id, concept_id)
    );

    -- Check course membership at write time. Startup replaces catalogue rows, so
    -- a cascading reference into concepts or questions would destroy history.
    CREATE TRIGGER check_placement_attempt BEFORE INSERT ON attempts
    WHEN NEW.placement_run_id IS NOT NULL BEGIN
      SELECT RAISE(ABORT, 'Invalid placement attempt') WHERE NOT EXISTS (
        SELECT 1 FROM placement_runs r
        JOIN concepts c ON c.course_id = r.course_id
        JOIN questions q ON q.concept_id = c.id
        WHERE r.id = NEW.placement_run_id AND r.user_id = NEW.user_id
          AND c.id = NEW.concept_id AND q.id = NEW.question_id
      );
      SELECT RAISE(ABORT, 'No pending familiar result') WHERE NEW.placement_step = 'follow_up'
        AND NOT EXISTS (SELECT 1 FROM placement_results
          WHERE run_id = NEW.placement_run_id AND concept_id = NEW.concept_id
            AND level = 'familiar' AND follow_up_at IS NULL);
    END;

    CREATE TRIGGER check_placement_result BEFORE INSERT ON placement_results BEGIN
      SELECT RAISE(ABORT, 'Expected a matching version 2 probe') WHERE NOT EXISTS (
        SELECT 1 FROM placement_runs r
        JOIN attempts a ON a.placement_run_id = r.id
        WHERE r.id = NEW.run_id AND r.assessment_version = 2
          AND a.concept_id = NEW.concept_id AND a.placement_step = 'probe'
      );
    END;

    CREATE TRIGGER preserve_run_owner BEFORE UPDATE OF user_id, course_id, assessment_version ON placement_runs
    WHEN NEW.user_id <> OLD.user_id OR NEW.course_id <> OLD.course_id
      OR NEW.assessment_version <> OLD.assessment_version BEGIN
      SELECT RAISE(ABORT, 'Assessment history cannot be reassigned');
    END;

    CREATE TRIGGER preserve_placement_attempt BEFORE UPDATE OF
      placement_run_id, placement_step, user_id, concept_id, question_id, context ON attempts
    WHEN OLD.placement_run_id IS NOT NULL OR NEW.placement_run_id IS NOT NULL BEGIN
      SELECT RAISE(ABORT, 'Placement evidence cannot be reassigned');
    END;

    CREATE TRIGGER preserve_placement_result BEFORE UPDATE ON placement_results
    WHEN NEW.run_id <> OLD.run_id OR NEW.concept_id <> OLD.concept_id
      OR NEW.round_number <> OLD.round_number OR NEW.level <> OLD.level
      OR NEW.assessed_at <> OLD.assessed_at OR OLD.follow_up_at IS NOT NULL BEGIN
      SELECT RAISE(ABORT, 'Initial assessment results are permanent');
    END;
  `);
}
