# pip install antidetect
import asyncio

from antidetect import AiTasks

PROFILE = 'shop-1'
PROMPT = 'Open https://example.com and tell the {part} of the page'


async def ask_me(run):
    print(run.question.text, *run.question.answers, sep='\n- ')

    return await asyncio.to_thread(input, 'Your answer: ')


async def main():
    async with AiTasks() as ai:  # the app on this computer, its token comes from ANTIDETECT_TOKEN
        run = await ai.run(
            profile=PROFILE,
            prompt=PROMPT,
            values={'part': 'title'},
            on_question=ask_me,
        )
        print(run.status, run.result, run.reason, f'${run.cost_usd:.4f}')


asyncio.run(main())
