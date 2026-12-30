// Keep display names and notices separate from course IDs and stored progress.
export const courseCredits = new Map([
  ['clickhouse', {
    heading: <>ClickHouse<sup>®</sup> database</>,
    footer: (
      <footer className="foot course-credits">
        <details>
          <summary>Course sources and credits</summary>
          <p>
            Lessons and questions draw on the <a href="https://clickhouse.com/docs" target="_blank" rel="noreferrer">ClickHouse documentation</a> by ClickHouse, Inc. and its contributors.
            Adaptations use <a href="https://creativecommons.org/licenses/by-nc-sa/4.0/" target="_blank" rel="noreferrer">CC BY-NC-SA 4.0</a>.
            An earlier syllabus drew on <a href="https://altinity.com/clickhouse-training/" target="_blank" rel="noreferrer">Altinity's training outline</a>.
          </p>
        </details>
        <p>ARL is independent. Neither ClickHouse, Inc. nor Altinity sponsors or endorses this course.</p>
        <p>
          ClickHouse is a registered trademark of ClickHouse, Inc.{' '}
          <a href="https://clickhouse.com/" target="_blank" rel="noreferrer">https://clickhouse.com/</a>
        </p>
      </footer>
    ),
  }],
]);
