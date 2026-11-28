# Generated Dockerfile input encoding

## Purpose

Treat generated Rust workspace paths and base-image tokens as literal inputs.

## Requirements

### Requirement: Cargo workspace members are copied as literal paths

Generated Rust Dockerfiles SHALL use literal shell arguments and Dockerfile
`COPY` operands for workspace members. The CLI SHALL expand member globs on
the host and sort and deduplicate the discovered members.

#### Scenario: A member has syntax characters in its name

- **WHEN** a supported member name contains spaces, quotes, dollar signs, or literal glob characters
- **THEN** the generated commands and copy instructions treat the characters as part of the member's filename

### Requirement: Cargo member paths must stay inside the project

The CLI SHALL reject absolute member paths, parent traversal, control or
line-separator characters, and backslashes. Resolved member directories and
manifest files SHALL stay inside the project. Validation SHALL also run in
dry-run mode.

#### Scenario: Symlinked manifest points outside the project

- **WHEN** a workspace member's manifest resolves outside the project
- **THEN** the CLI reports the invalid path before generating the build files

### Requirement: Base-image and version inputs are validated before interpolation

A positional base image SHALL fit the syntax of one literal image-reference
token. The `--python` and `--rust` versions SHALL fit the syntax of one image
tag after adding the generated `-slim` suffix. The runtime checks image
availability and reference semantics.

#### Scenario: A version contains Dockerfile syntax

- **WHEN** a version contains a line break, whitespace, or a variable expression
- **THEN** the CLI rejects it before interpolating it into a Dockerfile
