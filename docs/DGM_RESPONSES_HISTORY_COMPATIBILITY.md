# DGM Responses history compatibility (development only)

The frozen job02 candidate-0000 emits `function_call_output/output` items but its
`convert_msg_history_openai` only recognizes Chat `role=tool/content`. Tool results
are therefore converted to empty role/content and ignored by `msg_history_to_report`.

The new adapter changes only the exactly SHA256-pinned converter function in the
ephemeral `/tmp/agent` copy before import. Other evolved code is untouched; evolved
converter functions fail closed. Stored snapshots, model wire, prompts, pytest
parser, native scores and search strategy are unchanged. The run manifest binds
the adapter digest. No model calls or formal experiment are part of this fix.

## Offline evidence and limits

Fixtures are function excerpts from frozen
`dev-dsflash-dgm-swe-loop-02/output_dgm/native/candidate-0000/agent/llm_withtools.py`
and `utils/swe_log_parsers.py`, plus two exact summary lines from
`invocations/selected-1810/trajectory.md` and `selected-1702/trajectory.md` in
`loop-02-completed.tar.gz`. They are implementation regression fixtures, NOT new
heldout tasks or measurement evidence. Parser tests retain upstream behavior:
summary counts and status-suffix verbose lines cannot become test identities;
a first result prefixed by `Tool Result:` also does not start with a status.

New loop invocations write `internal-report-diagnostics.json`. Empty/malformed
reports are explicitly unavailable, with measured score null. Nonempty reports
remain unverified and also have null measured score. This passive file does NOT
change native fallback-zero calculations or make them trustworthy measurements.
Frozen job02 files are not overwritten.

**Formal readiness remains blocked:** native backward search may select stale
reports, and reports lack final-patch/attempt-bound complete test-run provenance.
Quiet/truncated output and the recorded temporary dependency shims add further
limitations. Fixing format loss alone does not certify internal scoring, final
patch quality, independent official tests or formal experiment readiness.
