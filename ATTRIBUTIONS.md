# Attributions

The [MIT license](LICENSE) covers ARL's application code. Third-party material retains its own terms.

## ClickHouse® database course

See the [course license](courses/clickhouse/LICENSE.md) for reuse terms. ARL is an independent learning project. Neither ClickHouse, Inc. nor Altinity provides, sponsors or endorses this course.

### Technical documentation

The [course files](courses/clickhouse/content) draw on the [ClickHouse documentation](https://clickhouse.com/docs) by ClickHouse, Inc. and its contributors. ARL condenses explanations into lessons and turns examples into questions, answer choices and grading criteria. Each lesson lists its references in `source_urls`. Each question carries its own `source_url`.

For example, the [integrations lesson](courses/clickhouse/content/clickhouse.integrations.yaml) adapts the explanation of how queries reach external systems from [Table Engines for Integrations](https://clickhouse.com/docs/reference/engines/table-engines/integrations).

The [documentation license](https://github.com/ClickHouse/ClickHouse/blob/master/docs/LICENSE) is [Creative Commons Attribution-NonCommercial-ShareAlike 4.0 International](https://creativecommons.org/licenses/by-nc-sa/4.0/). This license also applies to adaptations of that material in ARL. When sharing those adaptations, credit the authors, link to the source and license, and identify your changes. Use the material only for noncommercial purposes and share further adaptations under the same or a compatible license. See the [full terms and warranty disclaimer](https://creativecommons.org/licenses/by-nc-sa/4.0/legalcode.en).

### Curriculum outline

The public [Altinity Administrator Training syllabus](https://altinity.com/clickhouse-training/) informed the original course outline. ARL now organises its [curriculum](courses/clickhouse/curriculum.yaml) around five areas of database work followed by practical scenarios. Rights in the earlier source outline remain with its owner.

## Review scheduling

Piotr Wozniak described [the SM-2 algorithm](https://super-memory.org/english/ol/sm2.htm) in *Optimization of Learning* (1990). ARL's [scheduler](server/src/scheduler.ts) borrows the idea of adjusting review intervals using an ease factor. ARL uses four grades, grade-specific intervals and a ten-minute retry after a missed answer.

## Project references

The centered README header takes inspiration from [Why Did It Move](https://github.com/Quantrail-Data/why-did-it-move). The [screenshots](docs/screenshots) show ARL running with a local demonstration profile.

The [server](server/package.json) uses [Express](https://github.com/expressjs/express) (MIT) and Eemeli Aro's [yaml](https://github.com/eemeli/yaml) (ISC). The [web app](web/package.json) uses [React and React DOM](https://github.com/facebook/react) (MIT). Refer to each installed package for its license and copyright notices.

## Trademark

See the [ClickHouse trademark policy](https://clickhouse.com/legal/trademark-policy).

ClickHouse is a registered trademark of ClickHouse, Inc. [https://clickhouse.com/](https://clickhouse.com/)
