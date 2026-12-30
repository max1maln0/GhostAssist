"""Local bilingual turn heuristics. No speech is sent for classification."""

import re
from collections import deque
from enum import Enum


class Decision(str, Enum):
    WAIT = "wait"
    ANSWER = "answer"
    IGNORE = "ignore"


def words(text):
    # C, C++ and C# are distinct interview topics even during rapid final events.
    return tuple(re.findall(r"[^\W_]+(?:\+\+|#)?", text.casefold().replace("ё", "е")))


class QuestionDetector:
    QUESTION = frozenset(
        "как какой какая какие чем что почему зачем где когда сколько кто можно "
        "how what why where when which who can could would should does is are do".split()
    )
    REQUEST = frozenset(
        "расскажи расскажите объясни объясните сравни сравните покажи покажите "
        "назови назовите опиши опишите приведи приведите tell explain describe compare "
        "show list give summarize define".split()
    )
    SHORT_REQUESTS = frozenset(
        "объясни объясните опиши опишите explain describe define".split()
    )
    FOLLOW_UP = frozenset("почему зачем пример подробнее why example".split())
    FILLERS = frozenset("а ну и пожалуйста скажи please so well actually".split())
    TRAILING = frozenset(
        "и или но про о об для от с в на к то потому and or but about the a to of for with".split()
    )
    SERVICE = tuple(
        words(phrase)
        for phrase in (
            "меня слышно",
            "слышно меня",
            "как слышно",
            "can you hear me",
            "can everyone hear me",
            "how are you",
            "how is everyone",
        )
    )

    def __init__(self, debounce=0.55):
        self.debounce = debounce
        self.pending = ""
        self.started = self.updated = 0.0
        self.recent = deque(maxlen=32)
        self.duplicates = 0

    def classify(self, text):
        tokens = words(text)
        if not tokens or any(
            len(tokens) <= len(phrase) + 3
            and any(tokens[i : i + len(phrase)] == phrase for i in range(len(tokens)))
            for phrase in self.SERVICE
        ):
            return Decision.IGNORE
        significant = tuple(token for token in tokens if token not in self.FILLERS)
        if not significant:
            return Decision.IGNORE
        first = significant[0]
        directed = (
            first in self.REQUEST
            or first in self.QUESTION
            or significant[:2] in (("в", "чем"), ("в", "каких"), ("с", "какими"))
        )
        if (
            len(significant) == 1
            and first in self.FOLLOW_UP
            and text.rstrip().endswith("?")
        ):
            return Decision.ANSWER
        punctuation = text.rstrip().endswith("?") and len(significant) >= 3
        if not directed and not punctuation:
            return Decision.IGNORE
        if (
            len(significant) < (2 if first in self.SHORT_REQUESTS else 3)
            or tokens[-1] in self.TRAILING
            or text.rstrip().endswith(("...", "…", ",", "—"))
        ):
            return Decision.WAIT
        return Decision.ANSWER

    def observe_speech(self, now):
        if self.pending:
            self.updated = now

    def add(self, text, now):
        ready = None
        tokens = words(text)
        previous = words(self.pending)
        if tokens in (
            ("спасибо",),
            ("понятно",),
            ("хорошо",),
            ("thanks",),
            ("thank", "you"),
        ):
            return None
        continuation = tokens[:1] in (("and",), ("or",), ("и",), ("или",))
        extension = bool(previous) and tokens[: len(previous)] == previous
        if (
            self.pending
            and self.classify(self.pending) is Decision.ANSWER
            and self.classify(text) is Decision.ANSWER
            and not continuation
            and not extension
        ):
            ready = self._finish(now)
        if self.pending and now - self.started <= max(4.0, 4 * self.debounce):
            if words(text) == words(self.pending):
                self.duplicates += 1
                return
            combined = (
                text
                if words(text)[: len(words(self.pending))] == words(self.pending)
                else self.pending.rstrip(" .…,") + " " + text
            )
        else:
            self.pending = ""
            combined = text
            self.started = now
        if self.classify(combined) is Decision.IGNORE:
            return ready
        self.pending = combined[-4000:]
        self.updated = now
        return ready

    def take(self, now):
        if not self.pending or now - self.updated < self.debounce:
            return None
        if self.classify(self.pending) is Decision.WAIT:
            if now - self.started > max(4.0, 4 * self.debounce):
                self.pending = ""
            return None
        return self._finish(now)

    def _finish(self, now):
        text, self.pending = self.pending, ""
        identity = words(text)
        if any(identity == key and now - time < 30 for key, time in self.recent):
            self.duplicates += 1
            return None
        self.recent.append((identity, now))
        return text
