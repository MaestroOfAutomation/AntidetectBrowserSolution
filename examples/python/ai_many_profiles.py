"""
Give one task to an AI in many profiles, each with its own value, three at a time.

pip install antidetect
"""
import asyncio

from antidetect import AiTasks

PROMPT = 'Open https://example.com and tell the {part} of the page'
PART_BY_PROFILE = {
    'shop-1': 'title',
    'shop-2': 'first sentence',
    'shop-3': 'address of the link',
}


async def main():
    """
    Start the task, print each result when it comes and what an unsuccessful run has done.
    """
    async with AiTasks() as ai:
        runs = await ai.start(
            prompt=PROMPT,
            values_by_profile={
                profile: {'part': part}
                for profile, part in PART_BY_PROFILE.items()
            },
            parallel=3,
        )
        for waiting in asyncio.as_completed([ai.wait(run) for run in runs]):
            run = await waiting
            print(f'{run.profile}: {run.status}', run.result)
            if run.question:
                print(f'  It asks: {run.question.text} Answer it in the app.')
            elif run.status != 'success':
                print(f'  {run.reason}')
                for step in await ai.list_steps(run):
                    print(f'  - {step.text}')


asyncio.run(main())
