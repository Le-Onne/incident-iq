# Evaluation: baseline (rules-v1)

Run 2026-12-18 15:53 UTC on 15 scenarios (12 answerable, 3 inconclusive).

| Metric | Value |
| --- | --- |
| Root-cause accuracy | 80% |
| Accuracy on answerable cases | 75% |
| Correct abstention on inconclusive cases | 100% |
| False conclusion rate | 20% |
| Missed (no cause named, answerable) | 0% |
| Evidence precision (signal level) | 81% |
| Evidence recall (required signals) | 46% |
| Cases citing a distractor | 20% |
| Tool calls per investigation | 4.0 |
| Tool calls per correct answer | 5.0 |
| Tool error rate | 0% |
| Latency mean / median / p95 | 0.01s / 0.02s / 0.02s |

## By case type

| Case type | Scenarios | Accuracy | False conclusions | Recall |
| --- | --- | --- | --- | --- |
| inconclusive | 3 | 100% | 0% | n/a |
| misleading | 3 | 0% | 100% | 28% |
| missing_data | 2 | 100% | 0% | 50% |
| multi_factor | 2 | 100% | 0% | 25% |
| standard | 3 | 100% | 0% | 50% |
| straightforward | 2 | 100% | 0% | 83% |

## By incident type

| Incident type | Scenarios | Accuracy | False conclusions |
| --- | --- | --- | --- |
| database_connection_exhaustion | 3 | 100% | 0% |
| deployment_regression | 2 | 50% | 50% |
| downstream_dependency_latency | 2 | 100% | 0% |
| network_failure | 3 | 67% | 33% |
| queue_backlog | 3 | 67% | 33% |
| resource_exhaustion | 2 | 100% | 0% |

## Cases

| Scenario | Case | Expected | Answer | Result | Recall |
| --- | --- | --- | --- | --- | --- |
| db_connection_exhaustion_001 | standard | database_connection_exhaustion @ payment-service | database_connection_exhaustion @ payment-service | correct | 50% |
| db_connection_exhaustion_003 | multi_factor | database_connection_exhaustion @ payment-service | database_connection_exhaustion @ payment-service | correct | 50% |
| db_connection_exhaustion_005 | missing_data | database_connection_exhaustion @ payment-service | database_connection_exhaustion @ payment-service | correct | 50% |
| deployment_regression_001 | standard | deployment_regression @ inventory-service | deployment_regression @ inventory-service | correct | 75% |
| deployment_regression_004 | misleading | deployment_regression @ inventory-service | network_failure @ inventory-service | false conclusion | 50% |
| downstream_latency_002 | straightforward | downstream_dependency_latency @ payment-service | downstream_dependency_latency @ payment-service | correct | 100% |
| downstream_latency_006 | inconclusive | no cause (inconclusive) | insufficient evidence | correct | n/a |
| network_failure_002 | straightforward | network_failure @ order-service | network_failure @ order-service | correct | 67% |
| network_failure_004 | misleading | network_failure @ order-service | resource_exhaustion @ order-service | false conclusion | 33% |
| network_failure_005 | missing_data | network_failure @ order-service | network_failure @ order-service | correct | 50% |
| queue_backlog_003 | multi_factor | queue_backlog @ order-queue | queue_backlog @ order-queue | correct | 0% |
| queue_backlog_004 | misleading | queue_backlog @ order-queue | network_failure @ order-queue | false conclusion | 0% |
| queue_backlog_006 | inconclusive | no cause (inconclusive) | insufficient evidence | correct | n/a |
| resource_exhaustion_001 | standard | resource_exhaustion @ inventory-service | resource_exhaustion @ inventory-service | correct | 25% |
| resource_exhaustion_006 | inconclusive | no cause (inconclusive) | insufficient evidence | correct | n/a |
