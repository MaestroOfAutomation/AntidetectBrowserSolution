from antidetect.ai.constants import SILENT_PROXY_TEXT
from antidetect.ai.structures import AiRun, Verdict
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.run_words import RunWords
from antidetect.gui.structures import FailureGroup


class FailureReasons:
    """
    Failed runs of a start put together by the reason that they share.
    """

    def __init__(self, words: RunWords):
        self.words: RunWords = words

    @staticmethod
    def _find_proxy_reason(reason: str) -> str:
        """
        Find why a proxy has failed: 'Proxy http://… does not work: timeout' -> 'timeout'.
        """
        advice: str = SILENT_PROXY_TEXT.rpartition('{reason}')[2]
        start, mark, proxy_reason = reason.partition(' does not work: ')
        if not mark or 'proxy' not in start.casefold():
            return ''

        return proxy_reason.removesuffix(advice)

    def _generate_key(self, run: AiRun) -> tuple[str, str]:
        """
        Generate what runs with one reason have in common, the words of a model count as a whole.

        'The browser of Shop DE was closed' -> ('app', 'The browser of {name} was closed')
        """
        if run.is_reason_by_ai:
            return 'model', run.verdict_reason

        proxy_reason: str = self._find_proxy_reason(run.verdict_reason)
        if proxy_reason:
            return 'proxy', proxy_reason

        return 'app', run.verdict_reason.replace(run.profile_name, '{name}')

    def _generate_text(self, runs: list[AiRun]) -> str:
        """
        Generate the reason of some runs: 'The browser of Shop DE, Ads PL was closed'.
        """
        source, reason = self._generate_key(runs[0])
        if source == 'model':
            return reason

        if source == 'proxy':
            return say(
                'The proxy does not work: {reason}',
                reason=Formatter.proxy_error(reason),
            )

        names: str = Formatter.names([run.profile_name for run in runs])

        return say_finished(reason.replace('{name}', names))

    def group(
        self,
        runs: list[AiRun],
        verdict: Verdict = Verdict.FAILED,
    ) -> list[FailureGroup]:
        """
        Return the reasons of the runs with an outcome, the one of the most runs first.
        """
        runs_by_key: dict[tuple[str, str], list[AiRun]] = {}
        for run in runs:
            has_reason: bool = bool(run.verdict_reason) and not run.is_cut_short
            if run.verdict is verdict and has_reason:
                runs_by_key.setdefault(self._generate_key(run), []).append(run)
        groups: list[FailureGroup] = [
            FailureGroup(
                text=self._generate_text(same_runs),
                runs=same_runs,
                is_proxy_failure=source == 'proxy',
            )
            for (source, _), same_runs in runs_by_key.items()
        ]

        return sorted(groups, key=lambda group: len(group.runs), reverse=True)
