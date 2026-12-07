SHELL := /bin/bash
TILT_FNOX_PROFILE ?= workload-dev
export TILT_FNOX_PROFILE
CONFIG := AWS_PROFILE=$(TILT_FNOX_PROFILE) scripts/localdev-config.sh

.PHONY: sso config-create config-update config-show config-delete test-scripts env switch wipe

sso:
	@aws sts get-caller-identity --profile $(TILT_FNOX_PROFILE) >/dev/null 2>&1 || { \
		echo "No AWS SSO session for '$(TILT_FNOX_PROFILE)'. Run: aws sso login --profile $(TILT_FNOX_PROFILE)"; \
		echo "Different profile? make <target> TILT_FNOX_PROFILE=<profile>"; exit 1; }

config-create: sso
	@$(CONFIG) create
config-update: sso
	@$(CONFIG) update $(KEYS)
config-show: sso
	@$(CONFIG) show
config-delete: sso
	@$(CONFIG) delete

test-scripts:
	bash scripts/localdev-config.test.sh

env: sso
	@mkdir -p .tilt && { [ -f .tilt/inkeep-dev.env ] || (umask 077 && scripts/inkeep-secrets.sh generate > .tilt/inkeep-dev.env.tmp && mv .tilt/inkeep-dev.env.tmp .tilt/inkeep-dev.env); }
	@umask 077 && AWS_PROFILE=$(TILT_FNOX_PROFILE) mise x -- fnox export -o .env && cat .tilt/inkeep-dev.env >> .env
	@echo "Wrote .env from fnox.toml and .tilt/inkeep-dev.env, for docker compose and npm run dev."

### Tilt: the app runs from tilt-workspace (tiltfiles/agent-framework-demo) ###
CLUSTER_NAME  := localdev
REGISTRY_NAME := localdev
SNAPPT_TILT_WORKSPACE ?= ../tilt-workspace
TILT_NAMESPACE ?= tilt-$(USER)
BACKEND ?=

TILT_UP_CMD   := $(if $(BACKEND),mkdir -p .tilt && echo $(BACKEND) > .tilt/chat-backend && )cd $(SNAPPT_TILT_WORKSPACE) && tilt up -- agent-framework-demo lgtm $(APPS)
TILT_DOWN_CMD := cd $(SNAPPT_TILT_WORKSPACE) && tilt down

switch:
	@case "$(BACKEND)" in inkeep|parlant|langgraph) ;; *) echo "Usage: make switch BACKEND=inkeep|parlant|langgraph"; exit 1;; esac
	@mkdir -p .tilt && echo $(BACKEND) > .tilt/chat-backend
	@echo "Chat backend: $(BACKEND). A running Tilt picks it up on its own."

wipe:
	kubectl --context k3d-$(CLUSTER_NAME) -n $(TILT_NAMESPACE) delete deployment,statefulset,service,pvc,secret,configmap \
		-l 'app.kubernetes.io/instance in (travel-agent,travel-agent-db)' --ignore-not-found
	kubectl --context k3d-$(CLUSTER_NAME) -n $(TILT_NAMESPACE) delete pvc data-travel-agent-inkeep-doltgres-0 --ignore-not-found

ifneq ($(wildcard $(SNAPPT_TILT_WORKSPACE)/tilt.mk),)
include $(SNAPPT_TILT_WORKSPACE)/tilt.mk
else
$(warning tilt.mk not found at $(SNAPPT_TILT_WORKSPACE)/tilt.mk. Tilt targets (setup, up, down) need tilt-workspace cloned next to this repo, or SNAPPT_TILT_WORKSPACE set.)
endif
