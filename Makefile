# /!\ /!\ /!\ /!\ /!\ /!\ /!\ DISCLAIMER /!\ /!\ /!\ /!\ /!\ /!\ /!\ /!\/!\ /!\ /!\/!\
#
# This Makefile is only meant to be used for DEVELOPMENT purpose as we are
# changing the user id that will run in the container.
#
# PLEASE DO NOT USE IT FOR YOUR PRODUCTION...
#
# Ref:
#  - https://gitlab.com/tCR-lux/my-devops-playground/-/tree/master/Python/devloc
#  - https://github.com/NetCarapace/url-checker/blob/main/Makefile
# /!\ /!\ /!\ /!\ /!\ /!\ /!\ /!\ /!\ /!\ /!\ /!\ /!\ /!\ /!\ /!\ /!\ /!\/!\ /!\ /!\/!\
########################################################################################
# How-to use
########################################################################################
# Run the make with as follow:
#
# ```bash
# make ${make_target} \
#      version_repo="X.Y.Z" \
#      tag_message = "the message your may want to associate with the Git tag" \
# ```

##
# TODO improvement to avoid the ugly /dev/null in the stop recipes make call
# ifndef VERBOSE
#  VERBOSE := 0
# endif
# info_verbose = $(if $(filter 1,$(VERBOSE)),$(info $(1)))
# $(call info_verbose,This is printed only when VERBOSE=1)
##

BOLD := \033[1m
RESET := \033[0m
BLUE := \033[1;34m
GREEN := \033[1;32m
RED := \033[31m
BOLD_GREEN := \033[1;32m

UV_VERSION :=
UV ?= uv
export UV_PROJECT_ENVIRONMENT := $(CURDIR)/.venv
VERSION_FILE ?= version
VERSION := $(strip $(shell cat $(VERSION_FILE) 2>/dev/null))

########################################################################################
# PREAMBLE - OS AND DEPENDENCY CHECKS
########################################################################################
# Detect OS
UNAME_S := $(shell uname -s)
ifeq ($(UNAME_S),Linux)
    $(info ✅ Running on Linux)
    OS := Linux
	# Detect package manager
    ifneq (,$(shell command -v apt 2> /dev/null))
        PKG_MANAGER := apt
    else ifneq (,$(shell command -v dnf 2> /dev/null))
        PKG_MANAGER := dnf
    else ifneq (,$(shell command -v yum 2> /dev/null))
        PKG_MANAGER := yum
    else ifneq (,$(shell command -v zypper 2> /dev/null))
        PKG_MANAGER := zypper
    else ifneq (,$(shell command -v pacman 2> /dev/null))
        PKG_MANAGER := pacman
    else
        $(error ❌ Unable to detect package manager (apt, dnf, yum, zypper, or pacman))
    endif
    $(info ✅ Package manager detected: $(PKG_MANAGER))
else ifeq ($(UNAME_S),Darwin)
    $(info ✅ Running on macOS)
	$(info Might require to switch to gmake, GNU make)
	$(info also recommendations targetting apt should be replaced with your own toolset)
    OS := macOS
else
    $(error ❌ Unsupported OS: $(UNAME_S). Only Linux and macOS are supported.)
endif
UNAME_S :=

# Check for bash

ifeq (,$(shell command -v bash 2> /dev/null))
    $(error ❌ bash not found. Please install bash.)
else
    $(info ✅ bash found: $(shell command -v bash))
endif

# Check for uv
ifeq (,$(shell command -v $(UV) 2> /dev/null))
    $(error ❌ uv not found. Please install uv, ideally with your package manager, or from https://github.com/astral-sh/uv)
else
    UV_VERSION := $(shell $(UV) --version 2>/dev/null)
    $(info ✅ uv found: $(UV_VERSION))
endif


########################################################################################
# VARIABLES
########################################################################################

# Use Bash and its facilities
SHELL := /bin/bash

# this one is to bump version, different from PACKAGE_VERSION which only reads Version state
version_repo := "0.0.0"
#
tag_message := ""

rebuild := 1

# Legacy
# base_image := ubuntu:noble

########################################################################################
# RULES
########################################################################################

# So we do not need the @ to avoid Make print command
.SILENT:
#
.PHONY: configure_repo_dev \
		first_install \
		database_init \
		init_migrations_postgres \
		init_migrations_maria \
		new_migration_postgres \
		new_migration_maria \
		full_new_migration \
		run_posgtres \
		run_maria \
		full_run_postgres \
		full_run_maria \
		build_latest_local \
		dev_localinfra_postgres_run \
		dev_localinfra_maria_run \
		dev_localinfra_postgres_stop \
		dev_localinfra_maria_stop \
		full_dev_localinfra_postgres_stop \
		full_dev_localinfra_maria_stop \
		full_dev_localinfra_official_postgres_stop \
		format_and_lint \
		test \
		clean \
		coverageclean \
		distclean \
		nuke \
		nuke_volume \
		nuke_submodules \
		help
# Note: bump_version create a file :)

.ONESHELL:

# Init
########################################################################################
configure_repo_dev:
	##
	# Kept for legacy as comments and future adaption when running the app local in virtualenv (no Docker except dev infra)
	# In this project, the .env file is automatically run by the application
	# so we simply rely on switching postgres and mariadb environments at startup by
	# file permutation
	# We may add .envbuild file sources in the Makefile later
	#cp -n template.env .env.postgres
	#cp -n template.env .env.mariadb
	##
	# MacOS Tweak: Let's ignore the error exit code 1 on MacOS (file already exist -> no overwrite)
	cp -n conf/config.py.default conf/config.py
	cp -n conf/config_module.py.default conf/config_module.py
	cp -n conf/saml/settings.json.template conf/saml/settings.json
	cp -n conf/saml/advanced_settings.json.template conf/saml/advanced_settings.json
	#
	cp -n template.env.full.mariadb .env.full.mariadb.custom
	cp -n template.env.full.postgres .env.full.postgres.custom
	cp -n template.env.mariadb .env.mariadb.custom
	cp -n template.env.postgres .env.postgres.custom
	cp -n .env.build.maintained .env.build
	echo
	echo "The repository was configured for local dev running."
	echo
	echo -e "${BLUE}${BOLD}Please edit the files .env.*.custom and conf/config.py before proceeding.${RESET}"
	# TODO add the install deps with uv recipes -> Development lifecycle
	echo -e "${BLUE}${BOLD}Do not forget to run the database_init recipe at first install, aftert the docker-compose spawned.${RESET}"

first_install: configure_repo_dev reinit_submodules
	echo
	echo "💣 DO NOT RUN IN PRODUCTION !!! Press Enter to continue or Ctrl+C to exit"
	read -r wait_for_me
	$(UV) venv --allow-existing
	#$(UV) pip install -r requirements.txt
	$(UV) sync --locked

##
# Kept for legacy as comments and future adaption when running the app local in virtualenv (no Docker except dev infra)
# restore_requirements:
# 	echo "Restoring requirements files"
# 	cp -f requirements.txt.backup requirements.txt
# 	cp -f requirements.in.backup requirements.in
##

# Development lifecycle #
########################################################################################
# Dependencies

########################################################################################

# Database Management
new_migration_postgres: dev_localinfra_postgres_run
	# We stop dev infra on error on a the end - must be in single bash shell
	set -e
	trap '$(MAKE) dev_localinfra_postgres_stop -s >/dev/null' EXIT
	echo "Install the application in Local Dev first, with run_postgres or install_postgress"
	echo "Please remember that we force the rotation of the .env file to automate default runs"
	echo "Using this facility will override your custom changes as a collateral"
	echo "💣 DO NOT RUN IN PRODUCTION !!! Press Enter to continue or Ctrl+C to exit"
	read wait_for_me
	cp -f .env.postgres.custom .env
	echo "Waiting 5 seconds for database available..."
	sleep 5
	#
	VENV_DIR=".venv" ./migrate.sh --upgrade --env development
	echo "Database initialised and upgraded, when necessary applied"
	VENV_DIR=".venv" ./migrate.sh --migrate --env development
	echo "New migrations created, when applicable"
	VENV_DIR=".venv" ./migrate.sh --upgrade --env development
	echo "New migrations applied"
	rm .env

new_migration_maria: dev_localinfra_maria_run
	# We stop dev infra on error on a the end - must be in single bash shell
	set -e
	trap '$(MAKE) dev_localinfra_maria_stop -s >/dev/null' EXIT
	echo "Install the application in Local Dev first, with run_maria or install_maria"
	echo "Please remember that we force the rotation of the .env file to automate default runs"
	echo "Using this facility will override your custom changes as a collateral"
	echo "💣 DO NOT RUN IN PRODUCTION !!! Press Enter to continue or Ctrl+C to exit"
	read wait_for_me
	cp -f .env.mariadb.custom .env
	echo "Waiting 5 seconds for database available..."
	sleep 5
	#
	VENV_DIR=".venv" ./migrate.sh --upgrade --env development
	echo "Database initialised and upgraded, when necessary applied"
	VENV_DIR=".venv" ./migrate.sh --migrate --env development
	echo "New migrations created, when applicable"
	VENV_DIR=".venv" ./migrate.sh --upgrade --env development
	echo "New migrations applied"
	rm .env

full_new_migration:
	echo "💣 DO NOT RUN IN PRODUCTION !!! Press Enter to continue or Ctrl+C to exit";
	echo "The application must already be running in full Docker mode"
	echo "The last migration must have already been applied"
	echo "Up to the user to extract the file created inside the container"
	echo "(until the image is made immutable and the migration folder is mounted)"
	read wait_for_me
	echo "Waiting 5 seconds for database available..."
	sleep 5
	# The dockerised deployment owns the FLOWINTEL_APP_ENV definition at runtime
	# Also, no need for activating the venv as it is already included in the PATH in Docker
	docker exec -it flowintel bash -i ./migrate.sh --migrate
	echo "New migration created if new model found"
	sleep 1
	# The dockerised deployment owns the FLOWINTEL_APP_ENV definition at runtime
	# Also, no need for activating the venv as it is already included in the PATH in Docker
	docker exec -it flowintel bash -i ./migrate.sh --upgrade
	echo "New migrations applied"

# Install and Run Application
install_postgres: first_install dev_localinfra_postgres_run
	# We stop dev infra on error on a the end - must be in single bash shell
	set -e
	trap '$(MAKE) dev_localinfra_postgres_stop -s >/dev/null' EXIT
	cp -f .env.postgres.custom .env
	VENV_DIR=".venv" ./install.sh
	# Warning, by design, this will run in development mode even if we have a .env with FLOWINTEL_APP_ENV=production
	VENV_DIR=".venv" ./launch.sh -l
	echo "Press Enter to close..."
	read _
	sleep 1
	rm .env

install_maria: first_install dev_localinfra_maria_run
	# We stop dev infra on error on a the end - must be in single bash shell
	set -e
	trap '$(MAKE) dev_localinfra_maria_stop -s >/dev/null' EXIT
	cp -f .env.mariadb.custom .env
	VENV_DIR=".venv" ./install.sh
	# Warning, by design, this will run in development mode even if we have a .env with FLOWINTEL_APP_ENV=production
	VENV_DIR=".venv" ./launch.sh -l
	echo "Press Enter to close..."
	read _
	sleep 1
	rm .env

run_postgres: first_install dev_localinfra_postgres_run
	# We stop dev infra on error on a the end - must be in single bash shell
	set -e
	trap '$(MAKE) dev_localinfra_postgres_stop -s >/dev/null' EXIT
	echo "Install the application in Local Dev first, with run_maria or install_maria"
	echo "Please remember that we force the rotation of the .env file to automate default runs"
	echo "Using this facility will override your custom changes as a collateral"
	echo "💣 DO NOT RUN IN PRODUCTION !!! Press Enter to continue or Ctrl+C to exit"
	read wait_for_me
	cp -f .env.postgres.custom .env
	# Warning, by design, this will run in development mode even if we have a .env with FLOWINTEL_APP_ENV=production
	VENV_DIR=".venv" ./launch.sh -l
	echo "Press Enter to close..."
	read _
	sleep 1
	rm .env

run_maria: first_install dev_localinfra_maria_run
	# We stop dev infra on error on a the end - must be in single bash shell
	set -e
	trap '$(MAKE) dev_localinfra_maria_stop -s >/dev/null' EXIT
	echo "Install the application in Local Dev first, with run_maria or install_maria"
	echo "Please remember that we force the rotation of the .env file to automate default runs"
	echo "Using this facility will override your custom changes as a collateral"
	echo "💣 DO NOT RUN IN PRODUCTION !!! Press Enter to continue or Ctrl+C to exit"
	read wait_for_me
	cp -f .env.mariadb.custom .env
	# Warning, by design, this will run in development mode even if we have a .env with FLOWINTEL_APP_ENV=production
	VENV_DIR=".venv" ./launch.sh -l
	echo "Press Enter to close..."
	read _
	sleep 1
	rm .env

full_run_postgres: configure_repo_dev build_latest_local
	# We stop dev infra on error on a the end - must be in single bash shell
	set -e
	trap '$(MAKE) full_dev_localinfra_postgres_stop -s >/dev/null' EXIT
	cp -f .env.full.postgres.custom docker/.env
	docker compose -f docker/docker-compose-local-full-postgres.yml up
	echo "Press Enter to close..."
	read _

full_run_maria: configure_repo_dev build_latest_local
	# We stop dev infra on error on a the end - must be in single bash shell
	set -e
	trap '$(MAKE) full_dev_localinfra_maria_stop -s >/dev/null' EXIT
	cp -f .env.full.mariadb.custom docker/.env
	docker compose -f docker/docker-compose-local-full-maria.yml up
	echo "Press Enter to close..."
	read _

full_run_mysql: configure_repo_dev build_latest_local
	# We stop dev infra on error on a the end - must be in single bash shell
	set -e
	trap '$(MAKE) full_dev_localinfra_mysql_stop -s >/dev/null' EXIT
	cp -f .env.full.mysql.custom docker/.env
	docker compose -f docker/docker-compose-local-full-mysql.yml up
	echo "Press Enter to close..."
	read _

full_run_official_postgres: configure_repo_dev
	# We stop dev infra on error on a the end - must be in single bash shell
	set -e
	trap '$(MAKE) full_dev_localinfra_official_postgres_stop -s >/dev/null' EXIT
	cp -f .env.full.postgres.custom docker/.env
	docker compose -f docker/docker-compose.yml up
	echo "Press Enter to close..."
	read _
	sleep 1
	rm docker/.env

########################################################################################

# Test 🧪, Build 🌍 , Publish  🌬️ and Release 🔥
test: first_install
	VENV_DIR=".venv" FLOWINTEL_TEST_LOG=1 ./launch.sh -t

test_skipped: first_install
	VENV_DIR=".venv" FLOWINTEL_TEST_LOG=1 ./launch.sh -ts

test_new: first_install
	VENV_DIR=".venv" FLOWINTEL_TEST_LOG=1 ./launch.sh -tn

test_new_non_random: first_install
	VENV_DIR=".venv" FLOWINTEL_TEST_LOG=1 ./launch.sh -tnnr

test_parallel: first_install
	VENV_DIR=".venv" FLOWINTEL_TEST_LOG=1 ./launch.sh -tp

test_new_parallel: first_install
	VENV_DIR=".venv" FLOWINTEL_TEST_LOG=1 ./launch.sh -tnp

build_latest_local: nuke
ifeq ($(rebuild),1)
	echo "Image Rebuild rebuild requested"
	set -a; \
	source .env.build; \
	set +a; \
	GIT_SHORT=$$(git rev-parse --short HEAD) VERSION=$(VERSION) docker buildx bake -f docker-bake.hcl flowintel --load flowintel; \
	docker image inspect flowintel:latest >/dev/null; \
# Legacy
#	docker build \
#		--build-arg BASE_IMAGE="${base_image}" \
#		-f Dockerfile \
#		-t flowintel:latest \
#		.	
	# docker run --rm dhi.io/syft:latest ubuntu:latest
	echo "Image built"
else
	echo "Image Rebuild skipped"
endif

# Various Helpers
dev_localinfra_postgres_run:
	cp -f .env.postgres.custom docker/.env
	docker compose -f docker/docker-compose-local-infra-postgres.yml up

dev_localinfra_maria_run:
	cp -f .env.maria.custom docker/.env
	docker compose -f docker/docker-compose-local-infra-maria.yml up

dev_localinfra_postgres_stop:
	docker compose -f docker/docker-compose-local-infra-postgres.yml down
	sleep 1
	rm docker/.env

dev_localinfra_maria_stop:
	docker compose -f docker/docker-compose-local-infra-maria.yml down
	sleep 1
	rm docker/.env

full_dev_localinfra_postgres_stop:
	docker compose -f docker/docker-compose-local-full-postgres.yml down
	sleep 1
	rm docker/.env

full_dev_localinfra_maria_stop:
	docker compose -f docker/docker-compose-local-full-maria.yml down
	sleep 1
	rm docker/.env

full_dev_localinfra_mysql_stop:
	docker compose -f docker/docker-compose-local-full-mysql.yml down
	sleep 1
	rm docker/.env

full_dev_localinfra_official_postgres_stop:
	docker compose -f docker/docker-compose.yml down

################
# Housekeeping #
################
format_and_lint:
	$(UV) run pre-commit run --all-files --show-diff-on-failure --verbose;

bump_version: version
ifeq (${version_repo},"0.0.0")
	echo "❌ Provide version_repo=X.Y.Z on CLI"
	echo "Usage: make bump_version version_repo=1.2.3"
else
	echo "✅ Ensure clean working directory first"
	if ! git diff-index --quiet HEAD --; then \
		echo "❌ Working directory is dirty. Commit or stash changes first."; \
		exit 1; \
	fi

	test -z "$$(git status --porcelain)" || { echo "❌ Working directory is dirty. Commit or stash first."; exit 1; }

	git rev-parse -q --verify "refs/tags/$(version_repo)" >/dev/null && { echo "❌ Tag $(version_repo) already exists"; exit 1; } || true

	echo "🔄 Pulling latest changes..."
	git pull --ff-only

	echo "📝 Bumping repo to version ${version_repo}"
	echo ${version_repo} > version
	# GNU sed only:
	# #sed -i "s/.*version =.*/version = \"${version_repo}\"/" "pyproject.toml"
	# Should be compatible with GNU sed (Linux) and BSD sed (MacOS)
	# sed -i '0,/^version = ".*"/s//version = "$(version_repo)"/' pyproject.toml
	# Works with recent uv versions and is portable
	$(UV) version $(version_repo)

	$(MAKE) lock
	$(MAKE) lock_check export_requirements

	echo "📦 Staging changes..."
	git add version pyproject.toml uv.lock requirements.txt

	echo "💾 Committing changes..."
	git commit -m "chores(release): BUMP to version ${version_repo}"

	echo "🏷️  Creating tag ${version_repo}..."
	git tag -a ${version_repo} -m "${tag_message}"

	echo "🚀 Pushing to remote..."
	git push --atomic origin HEAD "refs/tags/$(version_repo)"

	echo "✅ Version bumped to ${version_repo}"
endif

clean:
	- rm -rf .venv .pytest_cache
	- find . -name __pycache__ -print0 | xargs -0 rm -rf
	- find . -name "*.pyc" -print0 | xargs -0 rm -rf
	- find . -name "*.egg-info" -print0 | xargs -0 rm -rf

coverageclean:
	rm -rf .coverage
	rm -rf .coverage.*
	rm -rf coverage.xml
	rm -rf htmlcov

distclean:
	rm -rf ./dist
	rm -rf ./build
	rm -rf ./.venv
	rm -rf logs

testclean:

nuke: clean distclean testclean coverageclean

nuke_volume:
	echo "💣 DO NOT RUN IN PRODUCTION !!! Press Enter to continue or Ctrl+C to exit"
	echo "💣 DO NOT RUN IN DEV IF YOU NEED TO KEEP YOUR DEV DATABASE DATA !!! Press Enter to continue or Ctrl+C to exit"
	read wait_for_me
	docker volume rm docker_flowintel_db -f
	docker volume rm docker_flowintel-data -f
	docker volume rm docker_flowintel-data-uploads -f
	docker volume rm docker_flowintel-history -f
	docker volume rm docker_flowintel-logs -f
	docker volume rm docker_flowintel_valkey-data -f

reinit_submodules:
	git submodule sync
	git submodule update --init


# Dev environment from the lockfile (strict)
sync:
	$(UV) sync --locked

# Re-resolve after editing pyproject.toml
lock:
	echo "🔒 Updating uv.lock..."
	$(UV) lock

# Upgrade all dependencies (review the diff!)
lock_upgrade:
	echo "🔒 Upgrading uv.lock..."
	$(UV) lock --upgrade

# CI gate: fail if uv.lock is stale
lock_check:
	echo "🔒 Checking uv.lock..."
	$(UV) lock --check

# requirements.txt for legacy installs/Docker
export_requirements: audit
	echo "🔒 Exporting uv.lock to requirements.txt ..."
	$(UV) export --locked --no-dev --no-emit-project --no-hashes --format requirements-txt -o requirements.txt
	$(UV) export --locked --only-group dev --no-emit-project --no-hashes --format requirements-txt -o requirements-dev.txt

# Vulnerability scan of locked deps
audit:
	echo "🔒 Auditing uv.lock..."
	$(UV) export --locked --no-dev --no-emit-project --no-header \
	--no-emit-package flowintel-mcp --no-emit-package pandoc-mermaid-filter \
	--no-emit-package fastmcp --no-emit-package diskcache \
	--format requirements-txt -o /tmp/flowintel-req-audit.txt
	AUDIT_IGNORE ?= --ignore-vuln PYSEC-2026-2447
	$(UV) run --no-project --with pip-audit pip-audit -r /tmp/flowintel-req-audit.txt --no-deps --disable-pip $(AUDIT_IGNORE)


########################################################################################


################
# Makefile Doc #
################

help :
	echo ""
	echo -e "${BLUE}${BOLD}### I am your quick and dirty Help file :) ###${RESET}"
	echo ""
	echo -e "${GREEN}${BOLD}# Run make with targets like:${RESET}"
	echo "make target someparameter=\"somevalue\" $(version_repo)"
	echo ""
	echo -e "${GREEN}# Available combinations arguments/targets/description:${RESET}"
	echo ""
	echo -e "${BOLD}🛠️  Initialize local dev environment:${RESET}"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "configure_repo_dev" "/" "Configure local .env files"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "first_install" "/" "configure_repo_dev, then create .venv and install locked dependencies (uv sync --locked)"
	echo ""
	echo -e "${BOLD}📦 Development lifecycle:${RESET}"
	printf "  %-20s %s %-20s %s %s\n" "[None]" "/" "new_migration_postgres" "/"  "Create a new migration file, Postgresql running as Dockerised Dev Infrastructure"
	printf "  %-20s %s %-20s %s %s\n" "[None]" "/" "new_migration_maria" "/"  "Create a new migration file, MariaDB running as Dockerised Dev Infrastructure"
	printf "  %-20s %s %-20s %s %s\n" "[None]" "/" "full_new_migration" "/"  "Create a new migration file, Fully Dockerised infrastructure must be running (Postgres AND MariaDB stack)"
	printf "  %-20s %s %-20s %s %s\n" "[None]" "/" "run_postgres" "/"  "Run Dev App + Dev Infrastructure (docker-compose with Postgres stack)"
	printf "  %-20s %s %-20s %s %s\n" "[None]" "/" "run_maria" "/"  "Run Dev App + Dockerised Dev Infrastructure (docker-compose with MariaDB stack)"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "full_run_postgres" "/"  "Run Dev App + Dockerised Dev Infrastructure fully Dockerised (docker-compose with Postgres stack)"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "full_run_maria" "/"  "Run Dev App + Dev Infrastructure fully Dockerised (docker-compose with MariaDB stack)"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "full_run_mysql" "/"  "Run Dev App + Dev Infrastructure fully Dockerised (docker-compose with MySQL stack)"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "full_run_official_postgres" "/"  "Run Dev App + Dockerised Dev Infrastructure fully Dockerised based on Official Docker image (docker-compose with Postgres stack)"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "dev_localinfra_postgres_run" "/"  "Manual Run Dev Infrastructure (docker-compose, Postgres stack)"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "dev_localinfra_maria_run" "/"  "Manual Run Dev Infrastructure (docker-compose, MariaDB stack)"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "dev_localinfra_postgres_stop" "/"  "Manual Stop Dev Infrastructure when things gone stuck (docker-compose, Postgres stack)"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "dev_localinfra_maria_stop" "/"  "Manual Stop Dev Infrastructure when things gone stuck (docker-compose, MariaDB stack)"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "full_dev_localinfra_postgres_stop" "/"  "Manual Stop Dev Full Infrastructure when things gone stuck (docker-compose, Postgres stack)"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "full_dev_localinfra_maria_stop" "/"  "Manual Stop Dev Full Infrastructure when things gone stuck (docker-compose, MariaDB stack)"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "full_dev_localinfra_mysql_stop" "/"  "Manual Stop Dev Full Infrastructure when things gone stuck (docker-compose, MySQL stack)"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "full_dev_localinfra_official_postgres_stop" "/"  "Manual Stop Dev Full Infrastructure based on Official Docker image when things gone stuck (docker-compose, Postgres stack)"
	echo ""
	echo -e "${BOLD}🐍 Dependencies management with uv:${RESET}"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "sync" "/" "Install locked dependencies into ./.venv (uv sync --locked). Use after clone/pull. Never edits uv.lock"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "lock" "/" "Re-resolve dependencies after editing pyproject.toml (uv lock); commit uv.lock afterwards"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "lock_upgrade" "/" "Upgrade all dependencies to latest allowed in uv.lock (review the diff, test, audit !)"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "lock_check" "/" "CI gate: faail if uv.lock is out of date (CI gate)"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "export_requirements" "/" "Export production requirements.txt from uv.lock (no dev group); runs audit in 2nd step; needs network"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "audit" "/" "Scan locked production dependencies for known vulnerabilities (pip-audit)"
	echo ""
	echo -e "${BOLD}🧪 Test, 🔥 Build, 🌬️  Publish and 🚀 Release (TODO)${RESET}"
	echo ""
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "build_latest_local" "/"  "Build the database agnostic Docker Image (Dockerfile)"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "test" "/"  "Run the tests with laumch.sh that leverages the uv-maintained environment, defaults to SQLite for DB"
	echo ""
	echo -e "${BOLD}🧹 Housekeeping:${RESET}"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "format_and_lint" "/" "Run the formatter and linter our of pre-commit hooks"
	printf "  %-20s %s %-20s %s %s\n" "[version_repo=X.Y.Z]" "/" "bump_version" "/" "Bump version (version file + pyproject.toml), refresh uv.lock, commit, tag and push"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "clean" "/" "Clean Python artifacts"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "coverageclean" "/" "Clean Coverage test artifacts"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "distclean" "/" "Clean Build and Dist artifacts"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "venvclean" "/" "Clean .venv artifacts"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "nuke" "/" "Chain the cleaning steps above"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "nuke_volume" "/" "Delete all Docker volumes (dangerous)"
	printf "  %-20s %s %-20s %s %s\n" "[none]" "/" "reinit_submodules" "/" "Reinitialise the Submodules"
	echo ""
	echo -e "${GREEN}${BOLD}💡 Examples:${RESET}"
	echo "  make configure_repo_dev"
	echo "  make full_run_postgres"
	echo "  make database_init # on first install, after docker-compose has been spawned in DEV only !"
	echo "  make bump_version version_repo=1.2.3 tag_message=\"Release v1.2.3\""
	echo ""
	echo -e "${GREEN}${BOLD}📝 Default arguments that can be superseded on CLI:${RESET}"
	echo "- version_repo=\"0.0.0\""
	echo "-	tag_message=\"\""
	echo ""
	echo "Important information about the assumptions behind the use of Docker"
	echo "/etc/docker/daemon.json:"
	echo "- newest Docker"
	echo "{"
	echo "  \"ipv6\": true,"
	echo "  \"ip6tables\": true"	
	echo "}"
	echo "- \"Legacy\" Docker"
	echo "{"
	echo "  \"ipv6\": true,"
	echo "  \"ip6tables\": true,"
	echo "  \"fixed-cidr-v6\": \"fd00::/80\","
	echo "  \"experimental\": true"
	echo "}"
	echo "- It is assumed that the Developer User account is part of groupd docker so that no need for sudo elevation in the scripts."
	echo "!!! This is assumed as a reasonible assumption ONLY in DEV on a single User system !!! Adapt accordingly to your policy."
	echo ""
	echo "Above, we made the distinction in between the run that are fully dockerised with the prefix \"full\""
	echo "and the run that leverage only the partial dockerised infrastructure (only database infrastructure) with no prefixes"
	echo ""
	echo "Fonts:"
	echo "sudo apt install fonts-firacode fonts-dejavu fonts-noto-color-emoji # Then restart Terminal"
	echo ""
	printf "\033[0;32m%s\033[0m\n" "Run 'make help' anytime for this reference"
