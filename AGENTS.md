# Agents in Project Gutenberg Mirror

This document defines the roles, responsibilities, and workflows for AI agents working on the Project Gutenberg Mirror project.

## Project Overview

**Goal**: To create a local, structured, and highly accessible mirror of the Project Gutenberg collection.
**License**: [GNU Affero General Public License v3](LICENSE)

## Agent Roles

### 📥 Downloader Agent
*   **Responsibility**: Fetching raw files from Project Gutenberg.
*   **Key Tasks**:
    *   Identify new or missing books from the source.
    *   Download files using robust error handling and retry logic.
    *   Store raw files in the `/raw` directory without modification.
*   **Constraint**: Must respect `robots.txt` and avoid overwhelming the source servers.

### 🛠️ Processor Agent
*   **Responsibility**: Cleaning and converting raw text files.
*   **Key Tasks**:
    *   Remove Project Gutenberg headers and footers.
    *   Convert text to standard formats (e.g., Markdown, EPUB, JSON).
    *   Ensure consistent encoding (UTF-8).
*   **Output**: Store processed files in the `/processed` directory.

### 🏷️ Metadata Agent
*   **Responsibility**: Extracting and structuring book information.
*   **Key Tasks**:
    *   Extract author, title, language, and subject from text or metadata sources.
    *   Generate structured metadata files (JSON or YAML).
*   **Output**: Store metadata in the `/metadata` directory.

### ✅ Validator Agent
*   **Responsibility**: Ensuring data integrity and quality.
*   **Key Tasks**:
    *   Verify that processed files match the intended format.
    *   Cross-reference metadata with file content.
    *   Check for corruption or incomplete downloads.

### 📝 Documentation Agent
*   **Responsibility**: Maintaining project structure and instructions.
*   **Key Tasks**:
    *   Update `AGENTS.md` when workflows change.
    *   Maintain technical documentation and usage guides.

## Standard Workflow

All agents should follow this general pipeline for a single book:

1.  **Discovery**: Identify a target book.
2.  **Download**: `Downloader Agent` fetches the file to `/raw`.
3.  **Process**: `Processor Agent` cleans and converts the file to `/processed`.
4.  **Metadata**: `Metadata Agent` extracts data to `/metadata`.
5.  **Validate**: `Validator Agent` confirms the entire set is correct.

## General Principles

*   **Idempotency**: All agent actions must be safe to repeat. If a file already exists and is valid, agents should skip it.
*   **Data Integrity**: Never modify files in the `/raw` directory.
*   **Logging**: All agents must provide clear, structured logs of their actions and errors.
*   **Communication**: When interacting with other agents, use the established file-based handoff (e.g., a file in `/raw` signals to the `Processor Agent` that work is ready).
