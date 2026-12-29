# Playbooks

Short role instructions for local models. Each one is distilled from the workflow stages in
`docs/WORKFLOW.md`, which draw on gstack (Garry Tan), pstack (Lauren Tan, Cursor) and tstack
(Theo Browne), all MIT. They're kept to a few hundred tokens on purpose, because small models
follow short, concrete rules much better than long skill files.

The tester has no playbook: proving is deterministic (it runs the acceptance tests), following
pstack's "build the lever" and "prove it works" principles. Its feedback to the executor is the
real pytest output, not a model's summary of it.
