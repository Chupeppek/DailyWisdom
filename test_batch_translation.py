
import asyncio
from translation import translate_quotes_batch


async def main():
    quotes = [
        {
            "text": "Discipline is the refinement of consciousness.",
            "author": "Jiddu Krishnamurti"
        },
        {
            "text": "It is better to offer no excuse than a bad one.",
            "author": "George Washington"
        },
        {
            "text": "We must cultivate our garden.",
            "author": "Voltaire"
        }
    ]

    try:
        results = await translate_quotes_batch(quotes)

        print(f"Успешно переведено: {len(results)}")

        for i, quote in enumerate(results, 1):
            print(f"\n{i}. {quote['text']}")
            print(f"   Автор: {quote['author']}")

    except Exception as error:
        print(f"Ошибка: {type(error).__name__}: {error}")


asyncio.run(main())
