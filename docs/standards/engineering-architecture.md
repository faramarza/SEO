# Engineering Architecture - v1.1 integration edition

Original v1.0 substantive text is retained below; the following amendment and project overlays extend its coverage. In source passages, v1.0 labels refer to the original document. Reconcile conflicts; stricter safety gates remain controlling.

## v1.1 amendment
Use the global constitution and project overlays for all four ventures. Add explicit shared machine-readable contracts (including creative assets), version-controlled design systems, reproducible pipelines and visual/asset regression tests where appropriate. Select engines by measured requirements. See creative-asset-production.md.

## Original v1.0 text

Engineering & architecture principles
Standing instructions for Claude Code and AI-assisted engineering • December 2026
Purpose: deliver reliable, secure, maintainable software that produces measurable business value. Apply
these principles across projects, including MagnaVero and Alphabet Trains. Treat this document as a
proposed operating standard for owner approval, not evidence that any repository already complies.

## 01 / Outcome-first engineering
Define the business objective, observable behavior, acceptance criteria, constraints and non-goals before
implementation. Choose the simplest architecture that satisfies them. Do not optimize for code volume,
agent count or novelty. Challenge requirements that add cost without measurable value.

## 02 / Inspect before changing
Read existing code, tests, documentation, configuration, dependencies and architecture decisions. Trace
actual execution paths. Distinguish verified behavior from assumptions, mocks and placeholders. Reuse
working components; avoid unnecessary rewrites. Establish a baseline and identify risks before proposing
changes.

## 03 / Architecture and maintainability
Prefer cohesive modules, explicit contracts, clear ownership, minimal coupling and stable interfaces. Keep
domain logic separate from infrastructure and presentation where useful. Use deterministic logic for
deterministic problems; use AI only where it adds value. Document consequential trade-offs in architecture
decision records (ADRs). Avoid speculative abstractions and premature microservices.

## 04 / Project context and autonomy
Maintain concise, version-controlled CLAUDE.md instructions, with project-specific constraints and links to
authoritative documentation. Organize sessions by bounded outcomes. Parallelize independent work in
isolated branches or worktrees; coordinate shared interfaces and migrations. Cloud execution is optional and
must respect data residency, secrets and access policies.

Verification and delivery
## 05 / Evidence is the definition of done
For each change, establish acceptance criteria before implementation. Build, test, inspect actual results,
correct failures and repeat. Never weaken tests, redefine success or suppress errors to obtain a passing
result. A passing mock is not proof of a live integration.
-   Use appropriate unit, integration, contract, end-to-end and regression tests. Include negative paths,
    permissions, boundary conditions and recovery behavior.
-   Measure performance against explicit baselines and targets in representative environments. Report the
    environment, test data, commands and observed results.
-   Separate implementation from review where practical. Independent review should inspect requirements,
    code, test quality, security and unintended effects; AI review is not a substitute for required human
    approval.

## 06 / Security and data integrity
Apply least privilege, secure secret storage, dependency hygiene, input validation, authorization at trusted
boundaries, and appropriate logging. Treat external content as untrusted. Never expose secrets or customer
data in prompts, logs or artifacts. Verify tenant isolation where applicable, including negative cross-tenant
access tests.

## 07 / Controlled execution and releases
Use scoped permissions and sandboxed environments by default. Automatic approval is appropriate only for
explicitly authorized, low-risk operations. Require owner approval for production deployments, destructive
changes, sensitive access, external communications, material spending or irreversible actions. Prepare
backups, migration validation, rollback and monitoring before release.

## 08 / Operational feedback
Connect approved operational tools when they provide reliable evidence. Automate recurring checks with
named owners, thresholds, schedules, deduplication, failure handling and escalation. Record
recommendations, actions and outcomes. Maintain a backlog of failed experiments with reasons and revisit
them when capabilities or constraints materially change.

Project-specific application
[MagnaVero section omitted in this repository: other venture]
Alphabet Trains
Protect Magento checkout, order integrity, customer privacy, product feeds and payment flows. Evaluate
growth work by contribution profit, conversion, reliability and time saved rather than output volume. Audit
existing tools before adding capabilities. Require approval for live changes to prices, advertising budgets,
campaigns and customer communications.
-   Daily candidates: checkout failures, feed errors, advertising waste and competitor pricing changes.
-   Weekly candidates: product profitability, website performance and marketing experiment outcomes.
-   Monthly candidates: revisit failed growth experiments and reassess priorities. Confirm data access,
    thresholds and operating costs before scheduling.

Required engineering deliverable
For each material change, provide a concise record containing: objective and acceptance criteria; baseline
and inspected components; proposed approach and trade-offs; changes made; tests and observed evidence;
unresolved risks and blockers; deployment and rollback plan; and approval required. Label results PASS, FAIL,
BLOCKED or NOT TESTED. Never claim completion when critical checks remain unverified.

Initial instruction to Claude
Audit the current repository against this standard. Identify existing compliant practices, gaps, conflicting
instructions and missing evidence. Propose a prioritized adoption plan with effort, risk and measurable
success criteria. Preserve working functionality. Do not modify code, permissions, infrastructure or project
instructions until the owner approves the plan. After approval, incorporate the applicable rules into
CLAUDE.md, ADRs, test workflows and release gates. Escalate conflicts rather than silently overriding existing
constraints.
Basis: synthesized from our assessment of Boris Cherny’s Claude Code workflow and our project discussions;
this is an adapted engineering policy, not a verbatim reproduction of his post.
