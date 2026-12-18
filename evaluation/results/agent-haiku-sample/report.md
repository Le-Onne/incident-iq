# Evaluation: agent (claude-haiku-5-5)

Run 2026-12-18 15:53 UTC on 15 scenarios (12 answerable, 3 inconclusive).

**Partial run:** a 15-scenario sample (2-3 per incident type, every case type), chosen to keep the run under $1; not the full 36.

| Metric | Value |
| --- | --- |
| Root-cause accuracy | 73% |
| Accuracy on answerable cases | 83% |
| Correct abstention on inconclusive cases | 33% |
| False conclusion rate | 27% |
| Missed (no cause named, answerable) | 0% |
| Evidence precision (signal level) | 77% |
| Evidence recall (required signals) | 100% |
| Cases citing a distractor | 67% |
| Tool calls per investigation | 32.2 |
| Tool calls per correct answer | 43.91 |
| Tool error rate | 1% |
| Latency mean / median / p95 | 248.45s / 258.77s / 353.97s |
| Tokens in / out | 5,341,638 / 835,230 |
| Estimated cost | $0.74 |

## By case type

| Case type | Scenarios | Accuracy | False conclusions | Recall |
| --- | --- | --- | --- | --- |
| inconclusive | 3 | 33% | 67% | n/a |
| misleading | 3 | 100% | 0% | 100% |
| missing_data | 2 | 50% | 50% | 100% |
| multi_factor | 2 | 50% | 50% | 100% |
| standard | 3 | 100% | 0% | 100% |
| straightforward | 2 | 100% | 0% | 100% |

## By incident type

| Incident type | Scenarios | Accuracy | False conclusions |
| --- | --- | --- | --- |
| database_connection_exhaustion | 3 | 67% | 33% |
| deployment_regression | 2 | 100% | 0% |
| downstream_dependency_latency | 2 | 50% | 50% |
| network_failure | 3 | 100% | 0% |
| queue_backlog | 3 | 67% | 33% |
| resource_exhaustion | 2 | 50% | 50% |

## Cases

| Scenario | Case | Expected | Answer | Result | Recall |
| --- | --- | --- | --- | --- | --- |
| db_connection_exhaustion_001 | standard | database_connection_exhaustion @ payment-service | database_connection_exhaustion @ payment-service | correct | 100% |
| db_connection_exhaustion_003 | multi_factor | database_connection_exhaustion @ payment-service | database_connection_exhaustion @ payment-service | correct | 100% |
| db_connection_exhaustion_005 | missing_data | database_connection_exhaustion @ payment-service | configuration_error @ payment-service | false conclusion | 100% |
| deployment_regression_001 | standard | deployment_regression @ inventory-service | deployment_regression @ inventory-service | correct | 100% |
| deployment_regression_004 | misleading | deployment_regression @ inventory-service | deployment_regression @ inventory-service | correct | 100% |
| downstream_latency_002 | straightforward | downstream_dependency_latency @ payment-service | downstream_dependency_latency @ payment-service | correct | 100% |
| downstream_latency_006 | inconclusive | no cause (inconclusive) | downstream_dependency_latency @ payment-service | false conclusion | n/a |
| network_failure_002 | straightforward | network_failure @ order-service | network_failure @ order-service | correct | 100% |
| network_failure_004 | misleading | network_failure @ order-service | network_failure @ order-service | correct | 100% |
| network_failure_005 | missing_data | network_failure @ order-service | network_failure @ order-service | correct | 100% |
| queue_backlog_003 | multi_factor | queue_backlog @ order-queue | application_bug @ order-queue | false conclusion | 100% |
| queue_backlog_004 | misleading | queue_backlog @ order-queue | queue_backlog @ order-queue | correct | 100% |
| queue_backlog_006 | inconclusive | no cause (inconclusive) | insufficient evidence | correct | n/a |
| resource_exhaustion_001 | standard | resource_exhaustion @ inventory-service | resource_exhaustion @ inventory-service | correct | 100% |
| resource_exhaustion_006 | inconclusive | no cause (inconclusive) | resource_exhaustion @ inventory-service | false conclusion | n/a |
