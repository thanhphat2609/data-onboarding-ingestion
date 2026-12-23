# Architecture Decision Records

Each ADR records one decision: its context, the decision, its consequences and the alternatives considered. ADRs are immutable once `Accepted`; a changed decision gets a new ADR that supersedes the old one.

Statuses: `Proposed` → `Accepted` | `Rejected`, later optionally `Superseded by ADR-XXXX`.

| ADR | Title | Status |
|---|---|---|
| [0001](0001-flink-on-kubernetes-operator.md) | Apache Flink 1.20 on the Flink Kubernetes Operator, one cluster per run | Superseded by 0007 |
| [0002](0002-bounded-batch-execution.md) | Bounded batch execution and completion detection | Proposed |
| [0003](0003-own-yaml-model.md) | Own YAML configuration model instead of Flink CDC pipeline YAML | Proposed |
| [0004](0004-lake-layout-and-delta-commit.md) | Lake layout by `ingest_date` and staged publishing | Proposed (pending Phase 2 spike) |
| [0005](0005-free-form-sql.md) | Free-form read-only SQL with AST validation and rewriting | Proposed |
| [0006](0006-scheduling.md) | On-demand runs first, Airflow for scheduling | Superseded by 0008 |
| [0007](0007-flink-standalone-session-cluster.md) | Apache Flink 1.20 standalone session cluster on VMs | Proposed |
| [0008](0008-airflow-dag-per-job.md) | Airflow orchestrates runs, one DAG per ingestion job | Proposed |
| [0009](0009-environments.md) | Non-prod on GitHub Codespaces, prod on two VMs | Proposed |
| [0010](0010-pyflink-runner.md) | PyFlink runner, Table API and SQL only | Proposed (pending Phase 2 spikes) |
| [0011](0011-shared-postgresql-server.md) | One shared PostgreSQL server, hosted by the onboarding agent stack | Proposed |
| [0012](0012-cicd-ssh-deploy.md) | Two-stage CI/CD: checks, then a manually approved deploy that builds on the VMs | Proposed (secrets amended by 0013) |
| [0013](0013-prod-settings-in-github.md) | Every prod setting in GitHub secrets and variables; the Deploy workflow writes the files on the VMs | Proposed |
| [0014](0014-prod-save-flow.md) | In prod, the UI saves through a pull request; source passwords are set by hand until Key Vault | Proposed |
| [0015](0015-rest-api-source-via-redpanda.md) | REST API sources: Airflow fetches into Redpanda, Flink reads the run's offset range as a bounded table | Proposed |
| [0016](0016-airflow-moves-to-orchestration.md) | Airflow moves to data-onboarding-orchestration | Accepted |
| [0017](0017-ui-opens-pull-requests-on-orchestration.md) | The Web UI opens pull requests on the orchestration repository; this repository keeps the runner | Accepted (amended by 0018) |
| [0018](0018-saves-live-in-their-pull-request.md) | A save lives only in its pull request; the lists show it as pending | Accepted |
| [0019](0019-runner-on-the-prototype-cluster.md) | The runner on the prototype cluster: what it reads, where it writes, how it is started | Accepted (prototype) |
| [0020](0020-flink-verifies-and-publishes.md) | Flink counts, verifies and publishes; Airflow only calls its REST API | Accepted |

## Template

```markdown
# ADR-XXXX: Title

- Status: Proposed
- Date: YYYY-MM-DD

## Context
## Decision
## Consequences
## Alternatives considered
```
