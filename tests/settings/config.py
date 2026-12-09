# Copyright 2026 The Groundwork Authors. SPDX-License-Identifier: MIT
"""Tests: groundwork.yaml is parsed, validated and mapped."""

import datetime
import pathlib
import tempfile
from typing import Any

import pydantic
import pytest
import yaml

from groundwork.core import errors
from groundwork.core import values
from groundwork.settings import config
from groundwork.settings import template

MINIMAL: dict[str, Any] = {"version": "0.5"}


def full() -> dict[str, Any]:
    """Builds the starter configuration as a mapping.

    Returns:
        The template's parsed YAML.
    """
    document = yaml.safe_load(template.TEMPLATE)
    assert isinstance(document, dict)
    return document


def read(document: object) -> config.Config:
    """Writes a document to a file and loads it.

    Args:
        document: The YAML document to write.

    Returns:
        The loaded configuration.
    """
    with tempfile.TemporaryDirectory() as folder:
        path = pathlib.Path(folder) / "groundwork.yaml"
        path.write_text(yaml.safe_dump(document), encoding="utf-8")
        return config.load(path)


def rejects(document: object) -> str:
    """Asserts a document is invalid and returns the message.

    Args:
        document: The YAML document to load.

    Returns:
        The message of the Invalid raised.
    """
    with pytest.raises(errors.Invalid) as caught:
        read(document)
    return str(caught.value)


def test_minimal() -> None:
    """Only the version is required; every block has defaults."""
    loaded = read(MINIMAL)
    assert loaded.access.mode == "user"
    assert loaded.models.egress == "deny"
    assert loaded.deploy is None
    assert loaded.watch.schedule == {"default": "daily"}


def test_full() -> None:
    """The plan's full configuration block loads."""
    loaded = read(full())
    assert loaded.sources[0].history.days == 90
    assert loaded.evaluation.split.seed == 7
    assert loaded.deploy is not None and loaded.deploy.gate.access
    assert loaded.deploy.gate.sensitivity == 0.8


# Each trail names a mapping inside the full configuration; an unknown
# key placed there must be rejected.
TRAILS = (
    (),
    ("bundle",),
    ("models",),
    ("models", "builder"),
    ("models", "agent"),
    ("sources", 0),
    ("sources", 0, "history"),
    ("server",),
    ("server", "limits"),
    ("server", "google"),
    ("server", "vault"),
    ("server", "development"),
    ("watch",),
    ("evaluation",),
    ("evaluation", "split"),
    ("access",),
    ("deploy",),
    ("deploy", "gate"),
    ("deploy", "gate", "refusal"),
)


@pytest.mark.parametrize("trail", TRAILS)
def test_unknown(trail: tuple[str | int, ...]) -> None:
    """An unknown key is rejected at every level.

    Args:
        trail: The keys and indexes leading to one mapping.
    """
    document = full()
    node: Any = document
    for step in trail:
        node = node[step]
    node["surprise"] = 1
    assert "surprise" in rejects(document)


def test_documents() -> None:
    """Document collections reject unknown keys and two-word names."""
    document = dict(MINIMAL, documents={"statements": {"bucket": "gs://x/"}})
    entry = read(document).documents["statements"]
    assert (entry.basis, entry.currency, entry.ocr) == ("standalone", "", "")
    assert entry.xbrl is None and entry.project is None
    document["documents"]["statements"]["surprise"] = 1
    rejects(document)
    rejects(dict(MINIMAL, documents={"two_words": {"bucket": "gs://x/"}}))
    for gone in ("prefer", "dataset"):
        rejects(dict(MINIMAL, documents={"s": {"bucket": "x", gone: "y"}}))
    rejects(dict(MINIMAL, documents={"s": {"bucket": "x", "basis": "both"}}))


XBRL = {
    "name": "filings",
    "kind": "xbrl",
    "entities": ["0000320193"],
    "elements": {"pat": "us-gaap:ProfitLoss"},
    "agent": "GROUNDWORK_AGENT",
}


def test_xbrl() -> None:
    """An xbrl source names its agent by reference; collections link."""
    loaded = read(dict(MINIMAL, sources=[XBRL]))
    source = loaded.sources[0]
    assert source.entities == ("0000320193",)
    assert source.elements == {"pat": "us-gaap:ProfitLoss"}
    assert source.agent == "GROUNDWORK_AGENT" and source.url is None
    assert "never written" in rejects(
        dict(MINIMAL, sources=[{**XBRL, "agent": "Acme ops@acme.com"}])
    )
    rejects(dict(MINIMAL, sources=[{**XBRL, "elements": {"Pat": "x"}}]))
    linked = {"statements": {"bucket": "gs://x/", "xbrl": "filings"}}
    assert read(dict(MINIMAL, sources=[XBRL], documents=linked))
    assert "not an xbrl source" in rejects(dict(MINIMAL, documents=linked))
    warehouse = {"name": "filings", "kind": "bigquery"}
    rejects(dict(MINIMAL, sources=[warehouse], documents=linked))


def test_discover() -> None:
    """Discovery steps switch alone; mining needs a history file."""
    shop = {"name": "shop", "kind": "sqlite", "path": "shop.sqlite"}
    loaded = read(
        dict(MINIMAL, sources=[{**shop, "discover": ["dictionary"]}])
    )
    assert loaded.sources[0].discover == ("dictionary",)
    assert loaded.sources[0].history.path is None
    assert loaded.sources[0].samples, "values are sampled by default"
    kept = read(dict(MINIMAL, sources=[{**shop, "samples": False}]))
    assert not kept.sources[0].samples
    mined = {
        **shop,
        "discover": ["history", "dictionary"],
        "history": {"path": "history.jsonl", "database": "shop"},
    }
    source = read(dict(MINIMAL, sources=[mined])).sources[0]
    assert source.history.path == "history.jsonl"
    assert source.history.database == "shop"
    assert "needs history.path" in rejects(
        dict(MINIMAL, sources=[{**shop, "discover": ["history"]}])
    )
    rejects(dict(MINIMAL, sources=[{**shop, "discover": ["guess"]}]))


def test_words() -> None:
    """Source, pack and arm names must be one lowercase word."""
    rejects(dict(MINIMAL, sources=[{"name": "my_source", "kind": "logs"}]))
    rejects(dict(MINIMAL, packs=["Finance"]))
    rejects(dict(MINIMAL, evaluation={"arms": ["full-text"]}))


def test_twice() -> None:
    """Two sources cannot share a name."""
    source = {"name": "warehouse", "kind": "bigquery"}
    message = rejects(dict(MINIMAL, sources=[source, source]))
    assert "twice" in message


@pytest.mark.parametrize(
    "text,expected",
    [
        ("300s", datetime.timedelta(seconds=300)),
        ("15m", datetime.timedelta(minutes=15)),
        ("24h", datetime.timedelta(hours=24)),
        ("7d", datetime.timedelta(days=7)),
        ("2w", datetime.timedelta(weeks=2)),
        (datetime.timedelta(1), datetime.timedelta(1)),
    ],
)
def test_duration(text: object, expected: datetime.timedelta) -> None:
    """Durations are a count and one unit.

    Args:
        text: The duration as written.
        expected: The parsed duration.
    """
    assert config.duration(text) == expected


@pytest.mark.parametrize("text", ["24", "h", "1.5h", "7 d", "1y", 3600, None])
def test_malformed(text: object) -> None:
    """Anything else is not a duration.

    Args:
        text: A malformed duration.
    """
    with pytest.raises(ValueError):
        config.duration(text)


def test_durations() -> None:
    """Durations in the file are parsed, and bad ones rejected."""
    loaded = read(full())
    assert loaded.access.cache == datetime.timedelta(seconds=300)
    assert loaded.server.limits.window == datetime.timedelta(hours=24)
    rejects(dict(MINIMAL, server={"limits": {"window": "a day"}}))
    rejects(dict(MINIMAL, access={"cache": 300}))


def test_mode() -> None:
    """The mode is user, group or service; group needs accounts."""
    for mode in ("user", "service"):
        assert read(dict(MINIMAL, access={"mode": mode})).access.mode == mode
    groups = {"analysts@example.com": "reader@example.com"}
    loaded = read(dict(MINIMAL, access={"mode": "group", "groups": groups}))
    assert loaded.access.groups == groups
    rejects(dict(MINIMAL, access={"mode": "group"}))
    rejects(dict(MINIMAL, access={"mode": "admin"}))
    named = {"analysts": "reader@example.com"}
    message = rejects(dict(MINIMAL, access={"mode": "group", "groups": named}))
    assert "not an email" in message


def test_egress() -> None:
    """Denied egress allows only gemini and claude providers."""
    outside = {"provider": "openai", "model": "gpt"}
    rejects(dict(MINIMAL, models={"egress": "open"}))
    assert "Vertex" in rejects(dict(MINIMAL, models={"builder": outside}))
    rejects(dict(MINIMAL, models={"agent": outside}))
    claude = {"provider": "claude", "model": "claude-x"}
    assert read(dict(MINIMAL, models={"agent": claude}))
    allowed = {"egress": "allow", "builder": outside, "agent": outside}
    assert read(dict(MINIMAL, models=allowed)).models.agent == (
        config.Model(provider="openai", model="gpt")
    )


def test_local() -> None:
    """Denied egress accepts an Ollama model on this machine only."""
    for local in (
        {"provider": "litellm", "model": "ollama_chat/local"},
        {
            "provider": "litellm",
            "model": "ollama/local",
            "endpoint": "http://127.0.0.1:11434",
        },
    ):
        loaded = read(dict(MINIMAL, models={"builder": local}))
        assert loaded.models.builder.local()
    for remote in (
        {
            "provider": "litellm",
            "model": "ollama_chat/local",
            "endpoint": "http://gpu.example.com:11434",
        },
        {"provider": "litellm", "model": "openai/gpt"},
        {"provider": "anthropic", "model": "ollama/local"},
    ):
        message = rejects(dict(MINIMAL, models={"agent": remote}))
        assert "nor local" in message
    allowed = {
        "egress": "allow",
        "agent": {
            "provider": "litellm",
            "model": "ollama/local",
            "endpoint": "http://gpu.example.com:11434",
        },
    }
    assert not read(dict(MINIMAL, models=allowed)).models.agent.local()


def test_thinking() -> None:
    """Only an Ollama model may be told not to think."""
    quiet = {"provider": "litellm", "model": "ollama/local", "thinking": False}
    loaded = read(dict(MINIMAL, models={"agent": quiet}))
    assert loaded.models.agent.thinking is False
    assert read(MINIMAL).models.agent.thinking is None
    loud = {"provider": "gemini", "model": "gemini-x", "thinking": False}
    assert "Ollama" in rejects(dict(MINIMAL, models={"agent": loud}))
    wide = {"provider": "litellm", "model": "ollama/local", "window": 16384}
    assert read(dict(MINIMAL, models={"agent": wide})).models.agent.window
    narrow = dict(wide, window=0)
    rejects(dict(MINIMAL, models={"agent": narrow}))
    vertex = {"provider": "gemini", "model": "gemini-x", "window": 8}
    assert "Ollama" in rejects(dict(MINIMAL, models={"agent": vertex}))


def test_bounded() -> None:
    """Any model may cap its replies and bound each call in time."""
    bounded = {
        "provider": "gemini",
        "model": "gemini-x",
        "reply": 2048,
        "deadline": "300s",
    }
    agent = read(dict(MINIMAL, models={"agent": bounded})).models.agent
    assert agent.reply == 2048
    assert agent.deadline == datetime.timedelta(seconds=300)
    plain = read(MINIMAL).models.agent
    assert plain.reply is None and plain.deadline is None
    for wrong in ({"reply": 0}, {"deadline": "0s"}, {"deadline": "soon"}):
        rejects(dict(MINIMAL, models={"agent": dict(bounded, **wrong)}))


def test_roles() -> None:
    """Agent roles are optional models; synthesis needs two solvers."""
    gemini = {"provider": "gemini", "model": "gemini-x"}
    claude = {"provider": "claude", "model": "claude-x"}
    roles = {
        "paraphraser": gemini,
        "synthesizer": gemini,
        "solvers": [gemini, claude],
        "triage": claude,
    }
    models = read(dict(MINIMAL, models=roles)).models
    assert models.paraphraser == config.Model.model_validate(gemini)
    assert [solver.model for solver in models.solvers] == [
        "gemini-x",
        "claude-x",
    ]
    assert read(MINIMAL).models.triage is None
    same = dict(roles, solvers=[gemini, gemini])
    assert "different" in rejects(dict(MINIMAL, models=same))
    one = dict(roles, solvers=[gemini])
    assert "exactly two" in rejects(dict(MINIMAL, models=one))
    alone = {"synthesizer": gemini}
    assert "needs models.solvers" in rejects(dict(MINIMAL, models=alone))
    outside = {"provider": "openai", "model": "gpt"}
    assert "Vertex" in rejects(dict(MINIMAL, models={"triage": outside}))
    wide = {"solvers": [gemini, outside]}
    assert "Vertex" in rejects(dict(MINIMAL, models=wide))


def test_deployable() -> None:
    """Deploy refuses service mode and a missing deploy block."""
    document = full()
    deploy = config.deployable(read(document))
    assert deploy.worker.startswith("worker@")
    document["access"]["mode"] = "service"
    with pytest.raises(errors.Invalid, match="service"):
        config.deployable(read(document))
    with pytest.raises(errors.Invalid, match="no deploy"):
        config.deployable(read(MINIMAL))


def test_limits() -> None:
    """The server's limits map onto the core value."""
    document = full()
    document["server"]["limits"] = {
        "rows": 5,
        "bytes": 6,
        "window": "1h",
        "entries": 7,
        "size": 8,
        "budget": 9,
    }
    assert config.limits(read(document)) == values.Limits(
        rows=5,
        bytes=6,
        window=datetime.timedelta(hours=1),
        entries=7,
        size=8,
        budget=9,
    )
    assert config.limits(read(MINIMAL)) == values.Limits()
    assert config.limits(read(MINIMAL)).budget == 100 * 1024**3
    document["server"]["limits"] = {"budget": 0}
    assert config.limits(read(document)).budget == 0
    for wrong in (-1, "lots"):
        document["server"]["limits"] = {"budget": wrong}
        rejects(document)


def test_frozen() -> None:
    """A loaded configuration cannot be changed."""
    loaded = read(MINIMAL)
    with pytest.raises(pydantic.ValidationError):
        loaded.version = "0.5"  # type: ignore[misc]


def test_unreadable() -> None:
    """Missing files, bad YAML and non-mappings are invalid."""
    with tempfile.TemporaryDirectory() as folder:
        path = pathlib.Path(folder) / "groundwork.yaml"
        with pytest.raises(errors.Invalid):
            config.load(path)
        path.write_text("version: [", encoding="utf-8")
        with pytest.raises(errors.Invalid):
            config.load(path)
    assert "mapping" in rejects(["version"])
    rejects({})


def test_references() -> None:
    """Secrets are named by a variable or a resource, never written."""
    for name in ("SIGNING", "GROUNDWORK_SECRET", "projects/p/secrets/s"):
        server = {"secret": name, "google": {"client": name, "secret": name}}
        loaded = read(dict(MINIMAL, server=server))
        assert loaded.server.secret == name
        assert loaded.server.google.secret == name
    versioned = "projects/p/secrets/s/versions/3"
    assert read(dict(MINIMAL, server={"secret": versioned})).server.secret
    for value in ("hunter2", "s3cr3t-value", "projects/p/keys/k", "lower"):
        assert "never written" in rejects(
            dict(MINIMAL, server={"secret": value})
        )
        rejects(dict(MINIMAL, server={"google": {"client": value}}))


def test_additions() -> None:
    """The server, gate and deploy additions default sensibly."""
    loaded = read(MINIMAL)
    assert loaded.server.url is None and loaded.server.redirects == ()
    assert loaded.server.vault.collection == "tokens"
    assert loaded.server.codes == "codes"
    assert loaded.evaluation.endpoints == {}
    assert loaded.evaluation.identities == {}
    deploy = full()["deploy"]
    for key in ("scheduler", "number", "groups", "service", "job"):
        deploy.pop(key, None)
    loaded = read(dict(MINIMAL, deploy=deploy))
    assert loaded.deploy is not None
    assert loaded.deploy.scheduler is None and loaded.deploy.number == ""
    assert loaded.deploy.instances == 10 and loaded.deploy.auth is None
    assert loaded.deploy.job == "groundwork-job"
    assert loaded.deploy.gate.refusal == config.Refusal(
        accuracy=0.9, wrong=0.05
    )


def test_deploy() -> None:
    """The project number is digits; counts and shares are bounded."""
    deploy = full()["deploy"]
    assert read(dict(MINIMAL, deploy=dict(deploy, number=123))).deploy
    rejects(dict(MINIMAL, deploy=dict(deploy, number="12a")))
    rejects(dict(MINIMAL, deploy=dict(deploy, instances=0)))
    rejects(dict(MINIMAL, deploy=dict(deploy, auth="password")))
    refusal = {"refusal": {"accuracy": 1.5}}
    rejects(dict(MINIMAL, deploy=dict(deploy, gate=refusal)))


def test_version() -> None:
    """Only the format this code reads loads."""
    rejects({"version": "0.4"})
    rejects({"version": 0.5})


def test_removed() -> None:
    """Keys no command reads are gone, so setting one is an error."""
    for block, key in (
        ("bundle", "okf"),
        ("server", "trust"),
        ("server", "transport"),
        ("watch", "lease"),
        ("watch", "merge"),
        ("watch", "retention"),
        ("evaluation", "runs"),
        ("evaluation", "arms"),
        ("evaluation", "limits"),
        ("access", "visibility"),
        ("access", "sensitive"),
        ("deploy", "target"),
    ):
        document = full()
        document[block][key] = "stdio" if key == "transport" else {}
        rejects(document)
    document = full()
    document["evaluation"]["split"]["holdout"] = 0.3
    rejects(document)


def test_development() -> None:
    """Development callers belong to service mode alone."""
    server = {"development": {"principal": "dev@x.com", "enabled": True}}
    access = {"mode": "service"}
    loaded = read(dict(MINIMAL, server=server, access=access))
    assert loaded.server.development.principal == "dev@x.com"
    assert not read(MINIMAL).server.development.enabled
    assert "service only" in rejects(dict(MINIMAL, server=server))


def test_evaluation() -> None:
    """The self-test is off by default; runs archive to gs:// only."""
    loaded = read(MINIMAL)
    assert not loaded.evaluation.mutations
    assert loaded.evaluation.archive is None
    prefix = "gs://acme-runs/groundwork"
    archived = read(dict(MINIMAL, evaluation={"archive": prefix}))
    assert archived.evaluation.archive == prefix
    for bad in ("runs/", "s3://acme/runs", "gs://A/runs"):
        rejects(dict(MINIMAL, evaluation={"archive": bad}))


def test_watch() -> None:
    """A watch remote may not pass for a Git option."""
    remote = "https://git.example.com/acme/bundle.git"
    assert read(dict(MINIMAL, watch={"remote": remote})).watch.remote
    assert read(MINIMAL).watch.remote is None
    rejects(dict(MINIMAL, watch={"remote": "--upload-pack=x"}))
    rejects(dict(MINIMAL, watch={"remote": "two words"}))


def test_worker() -> None:
    """A deploy block names the job's own account."""
    deploy = full()["deploy"]
    del deploy["worker"]
    assert "worker" in rejects(dict(MINIMAL, deploy=deploy))
    sensitive = {"sensitivity": 1.5}
    rejects(dict(MINIMAL, deploy=dict(full()["deploy"], gate=sensitive)))


def test_identities() -> None:
    """Test identities name an account and its groups."""
    identities = {"restricted": {"name": "o@acme.com", "groups": ["x"]}}
    loaded = read(dict(MINIMAL, evaluation={"identities": identities}))
    assert loaded.evaluation.identities["restricted"].groups == ("x",)
    rejects(dict(MINIMAL, evaluation={"identities": {"two_words": {}}}))
    rejects(
        dict(
            MINIMAL,
            evaluation={"identities": {"x": {"name": "a", "surprise": 1}}},
        )
    )
