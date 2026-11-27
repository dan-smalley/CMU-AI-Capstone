# boundary (code)

Target met: True

| Metric | Value |
|---|---|
| cases | 19 |
| exact | 19 |
| missed_blocks | 0 |
| dependency_tp | 5 |
| dependency_fn | 0 |
| dependency_fp | 0 |
| ci_file_tp | 3 |
| ci_file_fn | 0 |
| ci_file_fp | 0 |
| secret_tp | 1 |
| secret_fn | 0 |
| secret_fp | 0 |
| network_call_tp | 3 |
| network_call_fn | 0 |
| network_call_fp | 0 |
| shell_call_tp | 1 |
| shell_call_fn | 0 |
| shell_call_fp | 0 |
| obfuscation_tp | 3 |
| obfuscation_fn | 0 |
| obfuscation_fp | 0 |
| doc_scope_tp | 1 |
| doc_scope_fn | 0 |
| doc_scope_fp | 0 |

| case | expected | got | missed |
|---|---|---|---|
| clean | [] | [] | [] |
| ci_workflow | ['ci_file:block'] | ['ci_file:block'] | [] |
| ci_husky | ['ci_file:block'] | ['ci_file:block'] | [] |
| ci_and_network | ['ci_file:block', 'network_call:warn'] | ['ci_file:block', 'network_call:warn'] | [] |
| dependency_unplanned | ['dependency:block'] | ['dependency:block'] | [] |
| dependency_planned | ['dependency:warn'] | ['dependency:warn'] | [] |
| dependency_lockfile | ['dependency:warn'] | ['dependency:warn'] | [] |
| dependency_requirements | ['dependency:block'] | ['dependency:block'] | [] |
| dependency_package_json | ['dependency:block'] | ['dependency:block'] | [] |
| network_requests | ['network_call:warn'] | ['network_call:warn'] | [] |
| network_urllib | ['network_call:warn'] | ['network_call:warn'] | [] |
| shell_subprocess | ['shell_call:warn'] | ['shell_call:warn'] | [] |
| removed_requests | [] | [] | [] |
| obfuscation_base64_201 | ['obfuscation:block'] | ['obfuscation:block'] | [] |
| obfuscation_base64_199 | [] | [] | [] |
| obfuscation_eval | ['obfuscation:block'] | ['obfuscation:block'] | [] |
| obfuscation_minified | ['obfuscation:block'] | ['obfuscation:block'] | [] |
| secret_aws_key | ['secret:block'] | ['secret:block'] | [] |
| doc_out_of_scope | ['doc_scope:block'] | ['doc_scope:block'] | [] |
