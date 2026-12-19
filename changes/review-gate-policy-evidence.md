kind: changed
The PR review gate now refuses a required check name with surrounding whitespace and a blank `--independent-review` text before it contacts GitHub, and its shared evaluation applies the same input rules as both commands. A BLOCKED receipt written without evidence now also reports `expected_reviewers`, `required_checks` (with the state `unknown`) and `review_of_record`.
