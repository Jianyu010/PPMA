# PPMA Runtime Contract Anti-corruption Model

## Purpose

CI gates prevent incompatible code changes from entering the main branch. Runtime
contract admission prevents already deployed APPs from joining the system with
incompatible capabilities.

## Two-layer protection

```
Pull Request
    |
    v
CI Contract Gate
    |
    v
Merge

APP Startup
    |
    v
Capability Handshake
    |
    v
Contract Admission
    |
    v
APP Active
```

## Runtime admission responsibilities

Runtime only decides compatibility:

- accept compatible APP registrations;
- reject missing capabilities;
- request migration handling for incompatible versions.

Runtime must not silently rewrite APP contracts.

## Contract ownership rule

The contract source remains under `contracts/`.

APPs declare capabilities through manifests, while bridge/runtime validates
compatibility before activation.

## Current implementation

The first runtime gate validates capability presence:

- `src/ppma/runtime/contract_admission.py`
- `src/ppma/runtime/contract_handshake.py`

Future extensions add semantic version compatibility and migration registry
validation.
