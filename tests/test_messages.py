from erbot.discord_bot.memory import ConversationMemory
from erbot.discord_bot.messages import split_message


def test_split_message_respects_limit_and_keeps_lines():
    text = "\n".join(f"줄 {i} " + "가" * 50 for i in range(100))
    chunks = split_message(text, limit=500)
    assert all(len(c) <= 500 for c in chunks)
    assert "\n".join(chunks).replace("\n", "") == text.replace("\n", "")


def test_split_message_cuts_a_single_very_long_line():
    chunks = split_message("x" * 1200, limit=500)
    assert [len(c) for c in chunks] == [500, 500, 200]


def test_memory_is_per_key_and_bounded():
    memory = ConversationMemory(max_turns=2)
    for i in range(3):
        memory.add(("ch", 1), f"q{i}", f"a{i}")
    memory.add(("ch", 2), "other", "x")
    history = memory.history(("ch", 1))
    assert [m["content"] for m in history] == ["q1", "a1", "q2", "a2"]
    memory.clear(("ch", 1))
    assert memory.history(("ch", 1)) == []
