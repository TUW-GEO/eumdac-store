"""eumdac-store mirrors: one DAG per mirror config, each keeping a rolling archive of one
EUMDAC collection in a directory or bucket, for whatever pipelines read it.

    download (outlet: the product's Asset) -> gaps

- ``download`` re-searches the trailing ``lookback_hours`` every run, so files EUMDAC
  publishes late still land; what is already stored is skipped.
- ``gaps`` lists the store and reports breaks in each group's time chain (e.g. per
  satellite) that begin in ``[end - lookback, end - settle)``. A gap fails the task — a
  health signal only: nothing runs after it and it holds nothing up.
- Retention is not the DAG's job: a lifecycle rule on the bucket (or a cleanup of the
  directory) ages files out.

Consumers know nothing about this DAG: they read the store, and may schedule on the
Asset (its URI is the product's prefix) when they run in the same Airflow.

Mirror configs: ``*.yaml`` in ``EUMDAC_MIRROR_CONFIG_DIR`` (default ``../mirrors`` next to
this folder). Each is an eumdac-store config plus a ``mirror:`` block (see
``mirrors/ascat_szf.yaml``); the store fields reach the container as ``EUMDAC_STORE_*``
environment variables, so the image needs no config file mounted.

Runner (``EUMDAC_MIRROR_RUNNER``):

- ``docker`` (default; radar01): ``docker run --rm`` of ``EUMDAC_MIRROR_IMAGE`` with
  ``EUMDAC_MIRROR_DOCKER_ARGS`` (credentials: an ``--env-file``, mounted AWS files, ...).
- ``kubernetes`` (EODC): a pod per task; credentials from the Secret named by the mirror's
  ``secret`` (default ``eumdac-mirror``), all of its keys as environment variables
  (``EUMDAC_KEY``/``EUMDAC_SECRET``, ``AWS_ACCESS_KEY_ID``/``AWS_SECRET_ACCESS_KEY``).

Imports only Airflow, PyYAML and the standard library (eumdac-store runs in the image).
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml
from airflow.sdk import DAG, Asset

RUNNER = os.environ.get("EUMDAC_MIRROR_RUNNER", "docker")
IMAGE = os.environ.get(
    "EUMDAC_MIRROR_IMAGE", "registry.git.geo.tuwien.ac.at/rs/developments/eumdac-store:latest"
)
CONFIG_DIR = Path(
    os.environ.get("EUMDAC_MIRROR_CONFIG_DIR", Path(__file__).resolve().parent.parent / "mirrors")
)
DOCKER_ARGS = os.environ.get("EUMDAC_MIRROR_DOCKER_ARGS", "")

#: the mirror block's keys and defaults
MIRROR_DEFAULTS = {
    "schedule": "0 * * * *",
    "start_date": None,  # required
    "lookback_hours": 24,
    "settle_hours": 6,
    "secret": "eumdac-mirror",
    "cpu": "1",
    "memory": "2Gi",
    # downloads are staged on local disk before upload (up to 10 in parallel)
    "ephemeral_storage": "8Gi",
    "timeout_minutes": 50,
}


def store_env(store: dict) -> dict[str, str]:
    """eumdac-store's config as EUMDAC_STORE_* variables (lists and dicts as JSON)."""
    env = {}
    for key, value in store.items():
        if value is None:
            continue
        text = json.dumps(value) if isinstance(value, (dict, list)) else str(value)
        env[f"EUMDAC_STORE_{key.upper()}"] = text
    return env


def product_uri(store: dict) -> str:
    return f"{str(store['download_root_dir']).rstrip('/')}/{store['product_name']}"


def _utc(value) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime):
        raise ValueError(f"start_date must be a datetime, not {value!r}")
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _task(task_id: str, name: str, args: list[str], env: dict, mirror: dict, **kwargs):
    common = dict(
        task_id=task_id,
        execution_timeout=timedelta(minutes=mirror["timeout_minutes"]),
        **kwargs,
    )
    if RUNNER == "kubernetes":
        from airflow.providers.cncf.kubernetes.operators.pod import KubernetesPodOperator
        from kubernetes.client import models as k8s

        return KubernetesPodOperator(
            name=f"eumdac-{re.sub(r'[^a-z0-9]+', '-', f'{name}-{task_id}'.lower())}",
            image=IMAGE,
            arguments=args,
            env_vars=env,
            env_from=[
                k8s.V1EnvFromSource(secret_ref=k8s.V1SecretEnvSource(name=mirror["secret"]))
            ],
            container_resources=k8s.V1ResourceRequirements(
                requests={
                    "cpu": mirror["cpu"],
                    "memory": mirror["memory"],
                    "ephemeral-storage": mirror["ephemeral_storage"],
                },
                limits={"memory": mirror["memory"], "ephemeral-storage": mirror["ephemeral_storage"]},
            ),
            get_logs=True,
            on_finish_action="delete_succeeded_pod",
            **common,
        )

    from airflow.providers.standard.operators.bash import BashOperator

    # values travel in the task's environment (-e NAME passes them on unquoted)
    flags = " ".join(f"-e {k}" for k in env)
    return BashOperator(
        bash_command=f"docker run --rm {flags} {DOCKER_ARGS} {IMAGE} " + " ".join(args),
        env=env,
        append_env=True,
        **common,
    )


def build_mirror(path: Path) -> DAG:
    spec = yaml.safe_load(path.read_text()) or {}
    mirror = {**MIRROR_DEFAULTS, **(spec.pop("mirror", None) or {})}
    store = spec
    name = path.stem
    if mirror["start_date"] is None:
        raise ValueError(f"{path}: mirror.start_date is required")
    env = store_env(store)
    uri = product_uri(store)
    end = "{{ data_interval_end.isoformat() }}"
    since = f"{{{{ (data_interval_end - macros.timedelta(hours={mirror['lookback_hours']})).isoformat() }}}}"
    settled = f"{{{{ (data_interval_end - macros.timedelta(hours={mirror['settle_hours']})).isoformat() }}}}"

    with DAG(
        dag_id=f"eumdac_mirror_{name}",
        description=f"eumdac-store mirror of {store.get('collection_id')} into {uri}",
        schedule=mirror["schedule"],
        start_date=_utc(mirror["start_date"]),
        catchup=False,
        max_active_runs=1,
        tags=["eumdac", "mirror"],
        doc_md=__doc__,
    ) as dag:
        download = _task(
            "download", name, ["download", "--start", since, "--end", end], env, mirror,
            retries=2, retry_delay=timedelta(minutes=5), retry_exponential_backoff=True,
            outlets=[Asset(uri)],
        )
        gaps = _task(
            "gaps", name, ["gaps", "--start", since, "--end", settled], env, mirror,
            retries=0,
            # a partly failed download still leaves a store worth checking
            trigger_rule="all_done",
        )
        download >> gaps
    return dag


for _path in sorted(CONFIG_DIR.glob("*.yaml")):
    globals()[f"eumdac_mirror_{_path.stem}"] = build_mirror(_path)
