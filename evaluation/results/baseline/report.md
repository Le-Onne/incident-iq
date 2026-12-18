# Evaluation: baseline (rules-v1)

Run 2026-12-18 13:16 UTC on 36 scenarios (30 answerable, 6 inconclusive).

| Metric | Value |
| --- | --- |
| Root-cause accuracy | 78% |
| Accuracy on answerable cases | 73% |
| Correct abstention on inconclusive cases | 100% |
| False conclusion rate | 22% |
| Missed (no cause named, answerable) | 0% |
| Evidence precision (signal level) | 87% |
| Evidence recall (required signals) | 47% |
| Cases citing a distractor | 17% |
| Tool calls per investigation | 4.0 |
| Tool calls per correct answer | 5.14 |
| Tool error rate | 0% |
| Latency mean / median / p95 | 0.02s / 0.02s / 0.03s |

## By case type

| Case type | Scenarios | Accuracy | False conclusions | Recall |
| --- | --- | --- | --- | --- |
| inconclusive | 6 | 100% | 0% | n/a |
| misleading | 6 | 0% | 100% | 29% |
| missing_data | 6 | 67% | 33% | 47% |
| multi_factor | 6 | 100% | 0% | 53% |
| standard | 6 | 100% | 0% | 53% |
| straightforward | 6 | 100% | 0% | 53% |

## By incident type

| Incident type | Scenarios | Accuracy | False conclusions |
| --- | --- | --- | --- |
| database_connection_exhaustion | 6 | 83% | 17% |
| deployment_regression | 6 | 67% | 33% |
| downstream_dependency_latency | 6 | 83% | 17% |
| network_failure | 6 | 83% | 17% |
| queue_backlog | 6 | 67% | 33% |
| resource_exhaustion | 6 | 83% | 17% |

## Cases

| Scenario | Case | Expected | Answer | Result | Recall |
| --- | --- | --- | --- | --- | --- |
| db_connection_exhaustion_001 | standard | database_connection_exhaustion @ payment-service | database_connection_exhaustion @ payment-service | correct | 50% |
| db_connection_exhaustion_002 | straightforward | database_connection_exhaustion @ payment-service | database_connection_exhaustion @ payment-service | correct | 50% |
| db_connection_exhaustion_003 | multi_factor | database_connection_exhaustion @ payment-service | database_connection_exhaustion @ payment-service | correct | 50% |
| db_connection_exhaustion_004 | misleading | database_connection_exhaustion @ payment-service | network_failure @ payment-service | false conclusion | 25% |
| db_connection_exhaustion_005 | missing_data | database_connection_exhaustion @ payment-service | database_connection_exhaustion @ payment-service | correct | 50% |
| db_connection_exhaustion_006 | inconclusive | no cause (inconclusive) | insufficient evidence | correct | n/a |
| deployment_regression_001 | standard | deployment_regression @ inventory-service | deployment_regression @ inventory-service | correct | 75% |
| deployment_regression_002 | straightforward | deployment_regression @ inventory-service | deployment_regression @ inventory-service | correct | 75% |
| deployment_regression_003 | multi_factor | deployment_regression @ inventory-service | deployment_regression @ inventory-service | correct | 75% |
| deployment_regression_004 | misleading | deployment_regression @ inventory-service | network_failure @ inventory-service | false conclusion | 50% |
| deployment_regression_005 | missing_data | deployment_regression @ inventory-service | application_bug @ inventory-service | false conclusion | 50% |
| deployment_regression_006 | inconclusive | no cause (inconclusive) | insufficient evidence | correct | n/a |
| downstream_latency_001 | standard | downstream_dependency_latency @ payment-service | downstream_dependency_latency @ payment-service | correct | 100% |
| downstream_latency_002 | straightforward | downstream_dependency_latency @ payment-service | downstream_dependency_latency @ payment-service | correct | 100% |
| downstream_latency_003 | multi_factor | downstream_dependency_latency @ payment-service | downstream_dependency_latency @ payment-service | correct | 100% |
| downstream_latency_004 | misleading | downstream_dependency_latency @ payment-service | network_failure @ payment-service | false conclusion | 67% |
| downstream_latency_005 | missing_data | downstream_dependency_latency @ payment-service | downstream_dependency_latency @ payment-service | correct | 100% |
| downstream_latency_006 | inconclusive | no cause (inconclusive) | insufficient evidence | correct | n/a |
| network_failure_001 | standard | network_failure @ order-service | network_failure @ order-service | correct | 67% |
| network_failure_002 | straightforward | network_failure @ order-service | network_failure @ order-service | correct | 67% |
| network_failure_003 | multi_factor | network_failure @ order-service | network_failure @ order-service | correct | 67% |
| network_failure_004 | misleading | network_failure @ order-service | resource_exhaustion @ order-service | false conclusion | 33% |
| network_failure_005 | missing_data | network_failure @ order-service | network_failure @ order-service | correct | 50% |
| network_failure_006 | inconclusive | no cause (inconclusive) | insufficient evidence | correct | n/a |
| queue_backlog_001 | standard | queue_backlog @ order-queue | queue_backlog @ order-queue | correct | 0% |
| queue_backlog_002 | straightforward | queue_backlog @ order-queue | queue_backlog @ order-queue | correct | 0% |
| queue_backlog_003 | multi_factor | queue_backlog @ order-queue | queue_backlog @ order-queue | correct | 0% |
| queue_backlog_004 | misleading | queue_backlog @ order-queue | network_failure @ order-queue | false conclusion | 0% |
| queue_backlog_005 | missing_data | queue_backlog @ order-queue | queue_backlog @ order-service | false conclusion | 0% |
| queue_backlog_006 | inconclusive | no cause (inconclusive) | insufficient evidence | correct | n/a |
| resource_exhaustion_001 | standard | resource_exhaustion @ inventory-service | resource_exhaustion @ inventory-service | correct | 25% |
| resource_exhaustion_002 | straightforward | resource_exhaustion @ inventory-service | resource_exhaustion @ inventory-service | correct | 25% |
| resource_exhaustion_003 | multi_factor | resource_exhaustion @ inventory-service | resource_exhaustion @ inventory-service | correct | 25% |
| resource_exhaustion_004 | misleading | resource_exhaustion @ inventory-service | network_failure @ inventory-service | false conclusion | 0% |
| resource_exhaustion_005 | missing_data | resource_exhaustion @ inventory-service | resource_exhaustion @ inventory-service | correct | 33% |
| resource_exhaustion_006 | inconclusive | no cause (inconclusive) | insufficient evidence | correct | n/a |
