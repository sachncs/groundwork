# Standards

Every rule here is checked in CI. A rule no tool can check is marked **(review)** and is part of code review.

## Style

| Rule | Checked by |
|---|---|
| Code lines ≤ 79 columns; docstring and comment lines ≤ 72 | Pyink, pylint, `tools/lint/width.py` |
| 4-space indentation; no backslash continuation | Pyink, pylint |
| Every file starts with the license header | `tools/lint/license.py` |
| Import modules and packages, not names (except `typing` and `collections.abc`); no relative imports | **(review)** |
| No mutable global state; constants in capitals | pylint naming; **(review)** |
| No `staticmethod`; `classmethod` only as a named constructor | `tools/lint/decorators.py` |
| No trivial getters or setters; properties only for trivially derived values | **(review)** |
| No metaclasses, custom descriptors or attribute magic; `dataclasses`, `enum` and `abc` are fine | pylint; **(review)** |
| Type annotations everywhere; `mypy --strict` passes | mypy |
| Functions stay short: ≤ 40 statements, ≤ 12 branches, ≤ 6 arguments | pylint |

## Names

Every name is one word, and the code reads as a story. The full convention, lexicon and exemptions are in [`naming.md`](naming.md). No name starts with an underscore: privacy comes from package boundaries and each package's documented API, not from prefixes.

## Documentation

Every module, class, function, method and property has a docstring. There are no exceptions for short or "private" code.

| Object | Must contain |
|---|---|
| module | summary; its part in the story; a usage example |
| class | summary; responsibility; `Attributes:` for every public attribute |
| function or method | summary written for the caller; `Args:`, `Returns:` or `Yields:`, `Raises:`; side effects stated |
| property | attribute style ("The trust tier."), not "Returns …" |
| seam (Protocol) | the contract its conformance suite checks |

Checked by pydocstyle (Google convention), pylint's parameter-documentation checks, interrogate at 100%, and doctests.

## Design

1. **Interfaces only at seams.** A Protocol exists only where two or more implementations are planned. Everything else is a concrete class or a function.
2. **Seams are structural.** Implementations don't inherit from the Protocol. Each seam has a conformance suite in `tests/conformance` that every implementation passes.
3. **Composition over inheritance.** Inheritance goes at most one level deep.
4. **Dependencies come in through constructors.** Only `groundwork/cli` chooses implementations.
5. **Values are frozen dataclasses**; behaviour lives in the classes that use them.
6. **One exception family,** rooted in `groundwork.core.errors.Error`.
7. **Stateless services:** state lives in the bundle, BigQuery or the vault, so every service scales out.

## Layers

```
cli
settings
evolve   release
server   evaluation
retrieval   watch   build
bundle   sources   documents   credentials   packs
core
```

A chapter imports only from chapters below it. `core` imports nothing else from Groundwork. Enforced by import-linter.

## Commands

```sh
uv run pyink --check groundwork tools tests
PYTHONPATH=. uv run pylint groundwork tools tests --ignore=fixtures
uv run mypy
uv run pydocstyle groundwork tools tests
uv run interrogate groundwork tools tests
uv run lint-imports
uv run python -m tools.lint.names
uv run pytest
```

`tests/lint/fixtures/violations.py` breaks every rule on purpose, and `tests/lint/rules.py` proves each breach is caught.
