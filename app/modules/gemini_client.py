from google import genai
from google.genai import types as genai_types
import json
import logging
import re
import time

logger = logging.getLogger(__name__)

def _clean_json(raw: str) -> str:
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    return raw.strip()

class GeminiClient:
    PROJECT  = "batl-rag-genai"
    LOCATION = "global"
    MODEL    = "gemini-3.5-flash"

    MAX_RETRIES            = 2
    RETRY_BACKOFF_SECONDS  = 2

    def __init__(self, api_key=None):
        try:
            self.client = genai.Client(
                vertexai=True,
                project=self.PROJECT,
                location=self.LOCATION,
            )
            logger.info("Gemini ready - %s @ %s", self.MODEL, self.LOCATION)
        except Exception as e:
            raise RuntimeError(f"Auth failed: {e}")

    def _call(self, prompt: str, temperature: float = 0.0, seed: int = 7) -> str:
        """temperature=0.0 (+ a fixed seed) is used for every pass by default.
        This matters most for Pass 1: it's framed as 'STRICT STATIC ANALYSIS'
        of facts that don't change between runs (the same source code has
        exactly one correct set of states/transitions/calls) — but with no
        temperature/seed pinned, the model was free to sample a different
        plausible-looking transition graph each time, which is exactly what
        produced two structurally different state machines from the same
        uploaded files (transition-phase chaining straight to execution vs.
        looping back through idle first, an extra input-mode branch
        appearing/disappearing, etc.). Pinning sampling doesn't make the API
        byte-for-byte reproducible (backend floating-point ordering can still
        vary slightly), but it removes the main source of run-to-run drift
        for what's supposed to be deterministic extraction."""
        last_exc = None
        config = genai_types.GenerateContentConfig(temperature=temperature, seed=seed)
        for attempt in range(self.MAX_RETRIES + 1):
            try:
                response = self.client.models.generate_content(
                    model=self.MODEL,
                    contents=prompt,
                    config=config,
                )
                return response.text
            except Exception as exc:
                last_exc = exc
                if attempt < self.MAX_RETRIES:
                    wait = self.RETRY_BACKOFF_SECONDS * (attempt + 1)
                    logger.warning(
                        "Gemini call failed (attempt %d/%d): %s — retrying in %ds",
                        attempt + 1, self.MAX_RETRIES + 1, exc, wait,
                    )
                    time.sleep(wait)
        logger.error("Gemini call failed after %d attempt(s): %s", self.MAX_RETRIES + 1, last_exc)
        raise last_exc

    PASS1_SYSTEM = """You are an expert embedded systems engineer performing STRICT STATIC ANALYSIS.

RULES — READ CAREFULLY:
- Extract ONLY information explicitly present in the source code.
- Do NOT invent state machines. A state machine requires ALL THREE of these in the code:
    1. An enum or #define list of named states
    2. A variable that holds the current state
    3. Code that changes behaviour based on that state variable. This can take
       ANY of these forms — all count equally:
         a. a switch(state) or if/else chain that branches on the state, OR
         b. direct reassignment of the state variable at different points in
            the control flow, guarded by conditions (e.g.
            ctx.mode = MODE_BUSY; ... ctx.mode = MODE_IDLE;), OR
         c. a function-pointer/dispatch table keyed by the state that invokes
            different callbacks per state (e.g.
            dispatchTable[state].onEnter(...),
            dispatchTable[state].onRun(...)) — this is a valid state
            machine even without a literal switch statement; the "transition"
            is the table lookup + call.
  If #1 or #2 is missing, OR none of 3a/3b/3c is present, return "state_machines": []
- A GENERIC FSM ENGINE (a reusable dispatcher that runs whichever state table
  is registered with it, as opposed to a fixed set of application states) is
  still a valid state machine to extract — just extract the engine's OWN
  states/phases (e.g. its internal lifecycle enum), not states that belong to
  whatever caller registers with it (those aren't visible in this file and
  must not be invented).
- For every state machine you DO find, extract it with full fidelity:
    - "initial_state" is the state the variable is initialised to (or the first
      case reached at startup). Leave "" if genuinely ambiguous.
    - "states" MUST include every named state from the enum/#define list, even
      if it has no explicit entry/exit code — in that case leave
      "entry_action"/"exit_action" as "".
    - "entry_action" / "exit_action": the exact function name or short code
      description that runs when entering/leaving that state (e.g. a call at
      the top/bottom of that state's case block). Leave "" if none exists —
      do NOT invent one.
    - "action" is the main function or behaviour that executes WHILE the FSM
      remains in / is processing that state — the primary body of that
      state's case block, its own step/update/execute/poll/handler function,
      or (for table-dispatch FSMs) the run/execute-style callback invoked
      for that state (e.g. dispatchTable[state].onRun). This is DISTINCT from entry_action (runs once
      on entering) and exit_action (runs once on leaving). Use the exact
      function name where one exists; otherwise a short code-accurate
      description of what runs. Leave "" if the state has no body beyond
      entry/exit — do NOT invent one.
    - "transitions" MUST include every state change you can identify (from
      a switch/if branch, a guarded reassignment, or a table-dispatch call).
      "event" and "guard" are TWO SEPARATE fields — do not merge them or
      leave one empty just because you filled the other:
        - "event": a SHORT plain-language description of what triggers the
          transition (e.g. "next state decoder execution completes").
          Keep this brief — the precise condition belongs in "guard", not
          here.
        - "guard": if the code has an explicit boolean condition gating the
          transition (an if/else-if condition, a ternary, etc.), extract
          the ENTIRE condition VERBATIM, character-for-character, exactly
          as written — including every clause of a compound expression
          (e.g. "onRun != NULL && snapshot[CURRENT_STATE] ==
          snapshot[PREVIOUS_STATE]", not just the
          first half). Do NOT paraphrase, summarize, or drop any part of
          a compound condition — if you can only find/verify part of it,
          that is a sign to look again at the code, not to truncate it.
          Leave "" ONLY if the transition is genuinely unconditional in
          the code (no if/guard at all governs it) — never leave it empty
          just because the condition was long.
      Also record which state it starts from ("from"), which state it goes
      to ("to"), and the function/action called during that transition, if
      any (else "").
- WATCH FOR THIS SPECIFIC TRAP — a state-variable assignment guarded by
  comparing the variable to ITS OWN CURRENT VALUE. This can show up under
  ANY naming convention (a field called `phase`, `mode`, `smState`,
  `ctx->state`, an enum called anything at all) — the pattern to recognize
  is structural, not about matching these particular names. Worked example
  using placeholder names S_B and S_C for two arbitrary states:

    if (var != S_B)
    {
       var = S_C;
    }
    doWork();
    var = S_A;

  Trace this by asking: "what is `var` at the moment this if-statement
  runs?" There are two distinct cases, and they produce TWO DIFFERENT
  transitions — you must extract BOTH if both are reachable, not just
  whichever one looks like the "normal" flow:
    Case 1 — var was something OTHER than S_B (e.g. S_A) when this code
      ran: the guard is TRUE, so `var = S_C` DOES execute. Correct
      transition: {"from": "S_A", ..., "to": "S_C"}.
    Case 2 — var was ALREADY S_B when this code ran (e.g. set moments
      earlier by another block above): the guard is FALSE, so `var = S_C`
      is SKIPPED — var simply stays S_B while doWork() still runs.
      Correct transition: {"from": "S_B", ..., "to": "S_B"} — a
      self-loop, same value on both sides. IT IS WRONG to record
      {"from": "S_B", ..., "to": "S_C"} for this case — that assignment
      never executes when the guard is false. This exact mistake
      (inventing an edge that would only exist if the guard had gone the
      other way) is the single most common error on this kind of guard,
      so double-check any transition you're about to write between two
      states whose names suggest a sequential progression (e.g. one
      "in-progress"-sounding state to a "next step"-sounding state) —
      verify there is a literal, unconditional-at-that-point assignment
      statement performing exactly that reassignment, not an assumption
      about what "should" come next based on the states' names.
  This pattern generalizes far beyond this one example: ANY time a state
  variable is compared to itself before being conditionally reassigned,
  regardless of what the variable or states are actually called in this
  specific file, work out both branches explicitly and extract only the
  transitions the code can actually take, never the one that "would make
  sense" by name alone.
- A SECOND TRAP TO WATCH FOR — a state variable set to an intermediate
  value inside one conditional block, then reassigned AGAIN,
  unconditionally with respect to its own value, later in the same
  execution path — even if that later line sits inside a different,
  unrelated guard (e.g. "only run this block if some_feature_enabled",
  not a guard on the variable itself). When this happens, any state
  reached only transiently within one function call, before being
  overwritten again before the function returns, must be modeled as
  PASSING THROUGH that transient state — do not treat the intermediate
  value as a permanent resting state and stop there. Worked example
  using placeholder names S_A/S_B/S_C and `var`:

    var = S_A;
    if (flagX) {
       var = S_B;
       doSomeWork();
    }
    if (flagY) {
       doOtherWork();
       var = S_C;
    }

  If flagX and flagY are both true in some execution, var visits
  S_A -> S_B -> S_C within a single call. Extract BOTH transitions:
  {"from": "S_A", "to": "S_B", "guard": "flagX"} AND
  {"from": "S_B", "to": "S_C", "guard": "flagY"} — do not stop at the
  first reassignment. If the later reassignment is ALSO guarded by
  comparing var to its own value, combine this with the first trap
  above: work out which branch actually executes before extracting
  the edge.
- Do NOT invent lifecycles, dependencies, or function callers.
- If evidence is missing, return empty arrays [].

Return ONLY valid JSON — no markdown, no prose.

{
  "project_summary": "",
  "language": "",
  "files": [
    {
      "name": "",
      "role": "",
      "includes": [],
      "defines": [],
      "globals": [],
      "functions": [
        {
          "name": "",
          "signature": "",
          "return_type": "",
          "params": [],
          "calls": [],
          "description": "",
          "is_isr": false,
          "is_critical": false
        }
      ]
    }
  ],
  "state_machines": [
    {
      "name": "",
      "description": "",
      "initial_state": "",
      "states": [
        {
          "name": "",
          "description": "",
          "entry_action": "",
          "action": "",
          "exit_action": ""
        }
      ],
      "transitions": [
        {
          "from": "",
          "event": "",
          "guard": "",
          "to": "",
          "action": ""
        }
      ]
    }
  ],
  "modules": [],
  "critical_functions": [],
  "isr_list": []
}"""

    def pass1_extract_architecture(self, source_bundle: str) -> dict:
        logger.info("Pass 1: Extracting architecture...")
        raw = self._call(
            f"{self.PASS1_SYSTEM}\n\n--- SOURCE CODE ---\n{source_bundle}"
        )
        try:
            data = json.loads(_clean_json(raw))
        except json.JSONDecodeError as exc:
            logger.error("Pass 1 JSON error: %s", exc)
            data = {
                "project_summary": "Parse error",
                "language": "Unknown",
                "files": [],
                "state_machines": [],
                "modules": [],
                "critical_functions": [],
                "isr_list": [],
            }
        logger.info("Pass 1 done - %d files", len(data.get("files", [])))

        if data.get("state_machines"):
            # Single-shot extraction of state machines has a known failure
            # mode: it invents "expected" transitions (e.g. assuming a
            # transition phase must lead into an execution phase) instead
            # of tracing subtle guards — self-referential ones especially
            # — line by line. A second, NARROWLY-SCOPED pass whose only
            # job is fact-checking the first pass's claims against the
            # source (with explicit citation-style grounding) catches
            # errors that get missed when one call is juggling every
            # section of the document at once. This always runs
            # automatically whenever state machines were found — it is
            # not optional, since state machine correctness is exactly
            # the thing this step exists to guarantee.
            try:
                data["state_machines"] = self._verify_state_machines(
                    data["state_machines"], source_bundle
                )
            except Exception as exc:
                logger.error(
                    "State machine verification pass failed (%s) — "
                    "keeping unverified Pass 1 extraction.", exc,
                )
        return data

    VERIFY_STATE_MACHINE_SYSTEM = """You are strictly FACT-CHECKING a previously-extracted finite state machine against its ORIGINAL source code. This is verification, not re-summarizing — be skeptical of every claim you're given.

You will receive the original source code, plus a JSON object of "states" and "transitions" that a prior analysis pass extracted from it. For EVERY transition given to you:

1. Locate the EXACT line(s) in the source that perform the state-variable reassignment this transition claims happens (the "to" state). If you cannot find a literal assignment statement that performs exactly this reassignment under exactly this condition, the transition is WRONG.
2. Trace the guarding condition precisely, including any nested if-statements between the top of the function and that assignment. Pay special attention to guards that compare the state variable to ITS OWN CURRENT VALUE — this can appear under any naming convention (a field called phase, mode, smState, ctx->state, etc.); the pattern is structural, not about matching specific names. Example using placeholder names S_B/S_C for two arbitrary states and `var` for an arbitrary state variable:
     if (var != S_B) { var = S_C; }
   If, at the point this runs, var is already S_B, this assignment is SKIPPED — var stays S_B. A transition claiming "from": "S_B", "to": "S_C" for this code would be WRONG; the correct entry is a self-loop: "from": "S_B", "to": "S_B". Apply this same reasoning regardless of what the real variable/state names in the source actually are.
2b. ALSO check whether the same variable is reassigned a SECOND time, unconditionally with respect to its own value, later in the same execution path — even inside a different, unrelated guard. If so, the transition set MUST include an edge from the earlier transient value to this final value. Do not treat a mid-function value as a permanent resting state if the same variable gets unconditionally overwritten again before the function/path ends.
3. If a transition is CORRECT as given (you found the exact assignment and the guard matches), keep it, but tighten the "guard" field to the verbatim source condition if it wasn't already exact.
4. If a transition is WRONG, CORRECT it to what the code actually does — including turning it into a self-loop, changing its "to" state, or removing it entirely if no real code path supports it.
5. If a REAL transition exists in the code but is MISSING from the input, add it.
6. Do the same fact-check for "entry_action"/"action"/"exit_action" on each state — correct or blank out any that don't correspond to a real function call in that state's actual code path.

Do not invent anything not grounded in literal source code. Do not simplify or paraphrase guard conditions — keep them as close to verbatim source text as possible.

Return ONLY valid JSON, no markdown, no commentary, in exactly this shape (same shape you were given):
{
  "states": [ {"name": "", "description": "", "entry_action": "", "action": "", "exit_action": ""} ],
  "transitions": [ {"from": "", "event": "", "guard": "", "to": "", "action": ""} ]
}"""

    def _verify_state_machines(self, state_machines: list, source_bundle: str) -> list:
        logger.info("Verifying %d state machine(s) against source...", len(state_machines))
        verified = []
        for sm in state_machines:
            if not isinstance(sm, dict):
                verified.append(sm)
                continue
            name = sm.get("name", "")
            payload = {
                "states": sm.get("states", []),
                "transitions": sm.get("transitions", []),
            }
            prompt = (
                f"{self.VERIFY_STATE_MACHINE_SYSTEM}\n\n"
                f"--- ORIGINAL SOURCE CODE ---\n{source_bundle}\n\n"
                f"--- EXTRACTED STATES/TRANSITIONS TO VERIFY ---\n"
                f"{json.dumps(payload, indent=2)}"
            )
            try:
                raw = self._call(prompt, temperature=0.0, seed=7)
                corrected = json.loads(_clean_json(raw))
                sm = dict(sm)
                before_t = len(sm.get("transitions", []))
                if isinstance(corrected.get("states"), list):
                    sm["states"] = corrected["states"]
                if isinstance(corrected.get("transitions"), list):
                    sm["transitions"] = corrected["transitions"]
                after_t = len(sm.get("transitions", []))
                logger.info(
                    "Verified '%s': %d state(s), %d transition(s) "
                    "(was %d transition(s) before verification).",
                    name, len(sm.get("states", [])), after_t, before_t,
                )
            except Exception as exc:
                logger.warning(
                    "Verification call failed for state machine '%s' (%s) — "
                    "keeping unverified extraction for this one.", name, exc,
                )
            verified.append(sm)
        return verified

    PASS2_SYSTEM = """You are a Senior Embedded Software Architect writing an onboarding design review document.

STRICT FORMATTING RULES:
- Write in PROSE paragraphs, NOT bullet points
- NO ASCII art, NO Mermaid code blocks
- Keep each section CONCISE — max 2-3 paragraphs
- Use EXACT function and field names from the source code
- Complexity values: for example plain text O(1) or O(N) — NO dollar signs, NO LaTeX

CRITICAL CONTENT RULES:
- Use ONLY information present in the Architecture JSON
- Do NOT invent states, transitions, callers, or dependencies
- OMIT SECTIONS ENTIRELY if no evidence exists — do NOT write "No evidence found in source"
  For example: if state_machines array is empty, skip Section 3 completely
  If a subsection has nothing to say, skip that subsection entirely
- Section 9 subsections: only write those where you have real observations from the code
- COMPLETENESS IS MANDATORY: the Complete API Summary table (Section 7) MUST
  contain one row for EVERY SINGLE function object across EVERY file in the
  JSON's "files" array — not a curated subset, not just the "important" or
  "critical" ones. If a file lists 20 functions, all 20 must appear as rows.
  Likewise, the Complete Function Analysis section (Section 8) MUST contain
  one "### functionName()" subsection for EVERY function that appears in
  Section 7 — 100% coverage, no omissions, no matter how many functions
  that is. Do not skip small helpers, getters, or one-line utility
  functions — every function extracted in the JSON gets its own row and its
  own subsection.
- Do NOT author a table of states/transitions in the State Machine Analysis
  section — that table is generated separately and inserted automatically.
  Just write the descriptive prose for that section as usual.

SECTION NUMBERING RULE — CRITICAL:
Number sections sequentially based on what is actually included.
If State Machine Analysis is skipped, renumber all subsequent sections:
  Function Call Graph becomes 3, Module Dependency Graph becomes 4,
  Key Data Structures becomes 5, Complete API Summary becomes 6,
  Complete Function Analysis becomes 7, Engineering Observations becomes 8.
Subsections must match their parent number (e.g. 3.1, 3.2 if parent is 3).
Never leave gaps in numbering.

Generate these sections (skip State Machine if no FSM evidence, renumber accordingly):

# [Module Name] Architecture Review & Onboarding Guide

Brief one-paragraph introduction.

## 1. Module Overview
### 1.1 Purpose and System Role
### 1.2 Core Responsibilities
### 1.3 Design Patterns
### 1.4 External Interactions

## 2. Primary Object Lifecycle
### 2.1 Creation Phase
### 2.2 Activation/Operational Phase
### 2.3 Destruction Phase
Always include 2.3. If no explicit destructor exists, describe how the caller is responsible for memory reclamation and what happens when the parent object is freed.

## [N]. State Machine Analysis
ONLY include if state_machines array in JSON is NOT empty. If empty — skip entirely and renumber.
Write 2-3 prose paragraphs describing the overall behaviour and purpose of the
state machine. Do NOT enumerate every state/transition here — the detailed
reference table is inserted automatically right after this section.

## [N]. Function Call Graph
Describe call hierarchy in prose. 2-3 sentences only. Do NOT repeat diagram content verbatim.

## [N]. Module Dependency Graph
Describe dependencies in prose.

## [N]. Key Data Structures
| Structure | Purpose | Important Fields | Used By |
|-----------|---------|-----------------|---------|

## [N]. Complete API Summary
| Function | Purpose | Complexity | Architectural Impact |
|----------|---------|------------|---------------------|

## [N]. Complete Function Analysis
This section MUST cover every single function listed in the Complete API
Summary table above — 100% of them, with no exceptions and no selection.
Do not stop early or summarize the remainder; give each function its own
subsection in the same format.
### functionName()
**Purpose:** one sentence
**When Used:** one sentence
**Workflow:** numbered list of 3-5 steps
**Interactions:** Called By / Calls
**Side Effects:** brief description

## [N]. Engineering Observations
Only write subsections where real observations exist from the code.
### N.1 Concurrency and Re-entrancy Risks
### N.2 Timing and Jitter Analysis
### N.3 Failure Path Mitigation
### N.4 Architectural Strengths
### 9.5 Maintenance Risks & Recommendations"""

    def pass2_generate_documentation(
        self, arch_json: dict, project_name: str, depth: str
    ) -> str:
        logger.info("Pass 2: Generating documentation...")
        prompt = (
            f"{self.PASS2_SYSTEM}\n\n"
            f"Project: {project_name}\n\n"
            f"--- ARCHITECTURE JSON ---\n{json.dumps(arch_json, indent=2)}"
        )
        doc = self._call(prompt)
        logger.info("Pass 2 done - %d chars", len(doc))
        return doc

    PASS3_SYSTEM = """Generate Mermaid diagrams from the Architecture JSON.

Return ONLY this JSON object — no markdown, no prose:

{
  "workflow": "",
  "callgraph": "",
  "dependency": "",
  "state_machine": ""
}

RULES:

workflow:
ALWAYS generate this if the JSON contains any functions.
Show the lifecycle of the module objects: creation/init → operational use → removal/destruction.
Use the actual function names from the JSON as node labels.
Minimum 12 nodes. Use --> arrows and {} diamonds for decisions.
Example structure: Start --> Init_List --> Init_Item --> Check_Insert_Type{} --> ...

callgraph:
Generate from the "calls" arrays in each function in the JSON.
Show which public functions call which internal macros/helpers.
Use graph TD format.

dependency:
Generate from the "includes" arrays in the JSON files.
Show file → header dependencies using graph LR format.

state_machine:
Check the state_machines array in the JSON.
If state_machines array has ANY entries — you MUST generate a stateDiagram-v2.
Use the states and transitions from the state_machines array directly.
If state_machines array is empty [] — return "".

NODE LABEL RULES:
- Max 18 characters
- Underscores not spaces
- No parentheses
- Abbreviate long names

Return empty string "" ONLY for state_machine when no FSM evidence exists.
workflow, callgraph, dependency should almost always have content."""

    def pass3_generate_mermaid(self, arch_json: dict) -> dict:
        logger.info("Pass 3: Generating diagrams...")
        raw = self._call(
            f"{self.PASS3_SYSTEM}\n\n--- ARCHITECTURE JSON ---\n{json.dumps(arch_json, indent=2)}"
        )
        try:
            diagrams = json.loads(_clean_json(raw))
        except Exception:
            diagrams = {}
        for key in ["workflow", "callgraph", "dependency", "state_machine"]:
            diagrams.setdefault(key, "")

        has_fsm = bool(arch_json.get("state_machines", []))
        if has_fsm and not diagrams.get("state_machine", "").strip():
            logger.warning(
                "state_machines present in JSON but diagram is empty — retrying..."
            )
            retry_prompt = (
                f"The architecture JSON below contains a state_machines array with data.\n"
                f"Generate ONLY a stateDiagram-v2 Mermaid diagram from it.\n"
                f"Return ONLY the raw Mermaid string, no JSON wrapper, no markdown fences.\n\n"
                f"--- ARCHITECTURE JSON ---\n{json.dumps(arch_json, indent=2)}"
            )
            try:
                retry_raw = self._call(retry_prompt).strip()
                retry_clean = re.sub(r"^```(?:mermaid)?\s*", "", retry_raw)
                retry_clean = re.sub(r"\s*```$", "", retry_clean).strip()
                if retry_clean.startswith("stateDiagram"):
                    diagrams["state_machine"] = retry_clean
                    logger.info("State machine diagram recovered on retry.")
                else:
                    logger.warning(
                        "Retry did not produce valid stateDiagram: %s", retry_clean[:80]
                    )
            except Exception as exc:
                logger.error("State machine retry failed: %s", exc)

        has_functions = any(
            f.get("functions") for f in arch_json.get("files", [])
        )
        if has_functions and not diagrams.get("workflow", "").strip():
            logger.warning(
                "Functions present in JSON but workflow diagram is empty — retrying..."
            )
            retry_prompt = (
                f"The architecture JSON below contains functions.\n"
                f"Generate ONLY a flowchart TD Mermaid diagram showing the module lifecycle:\n"
                f"initialization → operational use (insert/remove/read/write) → destruction.\n"
                f"Use actual function names from the JSON as node labels.\n"
                f"Minimum 12 nodes. Use --> arrows and {{}} for decisions.\n"
                f"Return ONLY the raw Mermaid string, no JSON wrapper, no markdown fences.\n\n"
                f"--- ARCHITECTURE JSON ---\n{json.dumps(arch_json, indent=2)}"
            )
            try:
                retry_raw = self._call(retry_prompt).strip()
                retry_clean = re.sub(r"^```(?:mermaid)?\s*", "", retry_raw)
                retry_clean = re.sub(r"\s*```$", "", retry_clean).strip()
                if retry_clean.startswith("flowchart") or retry_clean.startswith("graph"):
                    diagrams["workflow"] = retry_clean
                    logger.info("Workflow diagram recovered on retry.")
                else:
                    logger.warning(
                        "Retry did not produce valid flowchart: %s", retry_clean[:80]
                    )
            except Exception as exc:
                logger.error("Workflow retry failed: %s", exc)

        logger.info("Pass 3 done.")
        return diagrams