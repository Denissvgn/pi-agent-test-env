kind: changed

Contributor documentation now states that related tasks may share one branch and
one pull request as a batch, provided each task keeps its own commit range and its
own review of record and the pull request text lists each range. New tests check
that the contributor documentation states each working rule, lists the examples
check and marks the steps that need Docker or a person, and that its campaign
numbers for one, two and three reviewed Pi releases match what the indexed
campaign tool computes.
The adoption steps for a new Pi release now say that the pull request regenerates
`skill/MANIFEST.sha256`, and the pull request reference says that other pull
requests leave it alone.
