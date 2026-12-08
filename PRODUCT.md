# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

delegated: React + TypeScript + Assistant UI for the local web surface; Python standard-library HTTP/SSE adapter over the existing Jarvis broker, with no external cloud dependency.

## Users

The owner of Jarvis, working locally on Windows, who wants to submit an operational request and receive the finished result without manually invoking Codex.

## Product Purpose

Jarvis turns a natural-language request into an autonomous local Codex mission and presents its real state, final message, and produced artifacts. Success means the owner can submit, follow, reload, and open a completed delivery from the interface.

## Positioning

Jarvis is a thin operational interface over the existing mission broker: the core remains the authority for lifecycle and persistence while the UI makes the request-to-result path usable.

## Operating Context

The service runs locally on Windows, uses the existing SQLite mission persistence and Codex executor, and stores mission workspaces under authorized Jarvis directories. The first proof uses a short low-cost request that creates a verifiable artifact.

## Capabilities and Constraints

- Submit, inspect, list, stream events for, and cancel missions when the core supports cancellation.
- Recover real mission state after browser reload or reconnection; do not duplicate persistence or invent progress percentages.
- Present real artifacts and their locations, with opening limited to authorized mission workspaces.
- Start with the real Codex executor and the existing `D:\especialidades` catalog/skills contract.
- Keep the service local-only, with no Assistant Cloud, new LLM API, paid service, public exposure, or simulated executor integration.
- Do not modify, consult, index, or feed `D:\Romel` or `D:\Romel-Arquivo`.

## Brand Commitments

- Product name: MELO ONE.
- Assistant name is configurable; Jarvis remains the current personal assistant name.
- Lema: “Simplificar, não complicar.”
- Light and dark, modern, professional local-workspace identity using graphite and blue.
- Conversational work environment; technical execution details are optional and secondary.

## Evidence on Hand

- Existing operational baseline: `D:\nucleo-worktrees\E2E-001`.
- Existing mission broker, SQLite persistence, Codex adapter, and prior delivery artifacts in that baseline.
- No customer claims, testimonials, or external brand assets were provided; do not fabricate them.

## Product Principles

- Request to result should be a single understandable path.
- The core owns mission truth; the interface reflects it.
- Show evidence and artifacts, not decorative progress claims.
- Local by default and bounded to authorized workspaces.
- Keep advanced execution details available without making them the main task.

## Accessibility & Inclusion

The web interface must support keyboard navigation, visible focus, readable contrast, semantic labels, responsive layout, and clear loading, error, empty, and disabled states.
