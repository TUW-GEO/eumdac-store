"""eumdac-store fetch DAGs: one per fetch config, each keeping the rolling archive of one
EUMDAC collection (a directory or bucket) filled, for whatever pipelines read it.

    download (outlet: the product's Asset) -> gaps

- ``download`` re-searches the trailing ``lookback_hours`` every run, so files EUMDAC
  publishes late still land; what is already stored is skipped.
- ``gaps`` lists the store and reports breaks in each group's time chain (e.g. per
  satellite) that begin in ``[end - lookback, end - settle)``. A gap fails the task — a
  health signal only: nothing runs after it and it holds nothing up.
- Retention is not the DAG's job: a lifecycle rule on the bucket (or a cleanup of the
  directory) ages files out of the archive.

Consumers know nothing about this DAG: they read the archive and stage what they need, and
may schedule on the Asset (its URI is the product's prefix) when they run in the same
Airflow.

Fetch configs: ``*.yaml`` in ``EUMDAC_FETCH_CONFIG_DIR`` (default ``../fetch`` next to this
folder). Each is an eumdac-store config plus a ``fetch:`` block (see ``fetch/ascat_szf.yaml``);
the store fields reach the container as ``EUMDAC_STORE_*`` environment variables, so the
image needs no config file mounted.

Runner (``EUMDAC_FETCH_RUNNER``):

- ``docker`` (default; radar01): ``docker run --rm`` of ``EUMDAC_FETCH_IMAGE`` with
  ``EUMDAC_FETCH_DOCKER_ARGS`` (credentials: an ``--env-file``, mounted AWS files, ...).
- ``kubernetes`` (EODC): a pod per task in ``EUMDAC_FETCH_NAMESPACE`` (default: the
  provider's), the image pulled with the Secret ``EUMDAC_FETCH_IMAGE_PULL_SECRET`` (if set);
  credentials from the Secret named by the config's ``secret`` (default ``eumdac-fetch``),
  all of its keys as environment variables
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

RUNNER = os.environ.get("EUMDAC_FETCH_RUNNER", "docker")
#: the eumdac-store release this DAG is written for; bump it with the DAG (a release tag
#: vX.Y.Z builds the image eumdac-store:vX.Y.Z). EUMDAC_FETCH_IMAGE overrides the whole name.
RELEASE = "v0.3.1"
IMAGE = os.environ.get(
    "EUMDAC_FETCH_IMAGE", f"registry.git.geo.tuwien.ac.at/rs/developments/eumdac-store:{RELEASE}"
)
CONFIG_DIR = Path(
    os.environ.get("EUMDAC_FETCH_CONFIG_DIR", Path(__file__).resolve().parent.parent / "fetch")
)
DOCKER_ARGS = os.environ.get("EUMDAC_FETCH_DOCKER_ARGS", "")
NAMESPACE = os.environ.get("EUMDAC_FETCH_NAMESPACE") or None
IMAGE_PULL_SECRET = os.environ.get("EUMDAC_FETCH_IMAGE_PULL_SECRET") or None

#: the fetch block's keys and defaults
FETCH_DEFAULTS = {
    "schedule": "0 * * * *",
    "start_date": None,  # required
    "lookback_hours": 24,
    "settle_hours": 6,
    "secret": "eumdac-fetch",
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
    """The product's prefix, as eumdac-store's StoreConfig.product_dir."""
    return f"{str(store['download_root_dir']).rstrip('/')}/{store['product_name']}"


def _utc(value) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime):
        raise ValueError(f"start_date must be a datetime, not {value!r}")
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _task(task_id: str, name: str, args: list[str], env: dict, fetch: dict, **kwargs):
    common = dict(
        task_id=task_id,
        execution_timeout=timedelta(minutes=fetch["timeout_minutes"]),
        **kwargs,
    )
    if RUNNER == "kubernetes":
        from airflow.providers.cncf.kubernetes.operators.pod import KubernetesPodOperator
        from kubernetes.client import models as k8s

        pod_kwargs = {}
        if NAMESPACE:
            pod_kwargs["namespace"] = NAMESPACE
        if IMAGE_PULL_SECRET:
            pod_kwargs["image_pull_secrets"] = [k8s.V1LocalObjectReference(name=IMAGE_PULL_SECRET)]
        return KubernetesPodOperator(
            name=f"eumdac-{re.sub(r'[^a-z0-9]+', '-', f'{name}-{task_id}'.lower())}",
            image=IMAGE,
            arguments=args,
            env_vars=env,
            env_from=[
                k8s.V1EnvFromSource(secret_ref=k8s.V1SecretEnvSource(name=fetch["secret"]))
            ],
            container_resources=k8s.V1ResourceRequirements(
                requests={
                    "cpu": fetch["cpu"],
                    "memory": fetch["memory"],
                    "ephemeral-storage": fetch["ephemeral_storage"],
                },
                limits={"memory": fetch["memory"], "ephemeral-storage": fetch["ephemeral_storage"]},
            ),
            get_logs=True,
            on_finish_action="delete_succeeded_pod",
            **pod_kwargs,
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


def build_fetch(path: Path) -> DAG:
    spec = yaml.safe_load(path.read_text()) or {}
    fetch = {**FETCH_DEFAULTS, **(spec.pop("fetch", None) or {})}
    store = spec
    name = path.stem
    if fetch["start_date"] is None:
        raise ValueError(f"{path}: fetch.start_date is required")
    env = store_env(store)
    uri = product_uri(store)
    end = "{{ data_interval_end.isoformat() }}"
    since = f"{{{{ (data_interval_end - macros.timedelta(hours={fetch['lookback_hours']})).isoformat() }}}}"
    settled = f"{{{{ (data_interval_end - macros.timedelta(hours={fetch['settle_hours']})).isoformat() }}}}"

    with DAG(
        dag_id=f"eumdac_fetch_{name}",
        description=f"eumdac-store fetch of {store.get('collection_id')} into {uri}",
        schedule=fetch["schedule"],
        start_date=_utc(fetch["start_date"]),
        catchup=False,
        max_active_runs=1,
        tags=["eumdac", "fetch", "archive"],
        doc_md=__doc__,
    ) as dag:
        download = _task(
            "download", name, ["download", "--start", since, "--end", end], env, fetch,
            retries=2, retry_delay=timedelta(minutes=5), retry_exponential_backoff=True,
            outlets=[Asset(uri)],
        )
        gaps = _task(
            "gaps", name, ["gaps", "--start", since, "--end", settled], env, fetch,
            retries=0,
            # a partly failed download still leaves a store worth checking
            trigger_rule="all_done",
        )
        download >> gaps
    return dag


for _path in sorted(CONFIG_DIR.glob("*.yaml")):
    globals()[f"eumdac_fetch_{_path.stem}"] = build_fetch(_path)
