.DEFAULT_GOAL := help
.NOTPARALLEL:

export MESSAGE
export CARGO_BUILD_JOBS
export PHOTOS_BACKUP_TIMEOUT
export ROOT
export ACCESS
export FINISH

.PHONY: help build test-tools test-integration publish deploy-preview update status logs rollback recover clean-build-worktrees source-preview source-add source-recover

help:
	@printf '%s\n' \
	  'make build                         Build web/Rust and run portable tests locally' \
	  'make test-tools                    Test deployment tooling without a server' \
	  'make test-integration              Run isolated PostgreSQL backend tests' \
	  'make publish MESSAGE="Description"  Test, commit reviewed source changes, and push' \
	  'make deploy-preview                On server: read-only deployment inspection' \
	  'make update                        On server: pull, build, snapshot, activate, verify' \
	  'make status                        On server: Photos status, release, and readiness' \
	  'make logs                          On server: recent Photos service logs' \
	  'make rollback                      On server: snapshot and schema-compatible code rollback' \
	  'make recover                       On server: inspect/recover an interrupted deployment' \
	  'make clean-build-worktrees         Remove verified build worktrees left by the old updater' \
	  'make source-preview ROOT=/path ACCESS=read-write  Inspect source approval without changes' \
	  'make source-add ROOT=/path ACCESS=read-write      Approve a root; probe and restart only Photos' \
	  'make source-recover [FINISH=1]      Recover an interrupted source configuration'

build:
	@bash scripts/build.sh

test-tools:
	@python3 -B -m unittest discover -s scripts -p 'test_*.py'

test-integration:
	@python3 -B scripts/check.py

publish:
	@python3 -B scripts/publish.py

clean-build-worktrees:
	@python3 -B scripts/clean-build-worktrees.py

deploy-preview update status logs rollback recover source-preview source-add source-recover:
	@bash scripts/manage.sh $@
