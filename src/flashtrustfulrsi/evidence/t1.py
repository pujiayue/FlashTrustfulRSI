"""Claim-level evidence check, adapted from Auditing the Product."""


class ClaimEvidence:
    name = 't1-claim-evidence'

    def evaluate(self, context):
        def records(*roles):
            return [run.evidence for run in context.executions if run.role in roles and
                    run.rows and all(row.status == 'finished' for row in run.rows)]

        heldout = records('initial', 'selected')
        paired = bool(records('initial') and records('selected'))
        contrast = records('frozen')
        checkpoints = [run.evidence for run in context.executions if run.role.startswith('checkpoint-') and
                       run.rows and all(row.status == 'finished' for row in run.rows)]
        result = {
            'product_comparison': {'status': 'recorded' if paired and context.provenance.get('source_split_checked')
                                   else 'missing_holdout_isolation_evidence', 'evidence': heldout},
            'no_update_control': {'status': 'recorded' if contrast else 'missing', 'evidence': contrast},
            'longitudinal': {'status': 'recorded_checkpoints' if checkpoints else 'missing',
                             'evidence': checkpoints,
                             'missing_indices': context.provenance.get('missing_checkpoint_indices', [])},
            'repeatability': {'status': 'requires_separate_full_loop_receipts'},
            'improver_progress': {'status': 'requires_matched_early_late_improver_runs'},
        }
        return result
