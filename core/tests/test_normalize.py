import pytest

from hikari_core.text.normalize import normalize_for_tts as n


@pytest.mark.parametrize(
    "text, said",
    [
        # money: rupees after the amount, never dropped, commas and scales handled
        ("It costs ₹500.", "It costs 500 rupees."),
        ("₹10,000 only", "10000 rupees only"),
        ("Mujhe ₹200 chahiye", "Mujhe 200 rupees chahiye"),
        ("₹1.5 crore ka flat", "1.5 crore rupees ka flat"),
        ("Rs. 200 de do", "200 rupees de do"),
        ("Rs 99", "99 rupees"),
        ("INR 1 only", "1 rupee only"),
        ("₹2 lac", "2 lakh rupees"),
        ("₹5k", "5 thousand rupees"),
        ("₹500 rupees", "500 rupees"),  # no "rupees rupees"
        ("₹1,50,000", "1 lakh 50000 rupees"),
        # price ranges: one "rupees" at the end — not "₹500-600" → "500 rupees-600"
        ("₹500-600", "500 to 600 rupees"),
        ("₹500-₹600", "500 to 600 rupees"),
        ("Rs 200-300 ka", "200 to 300 rupees ka"),
        ("₹500-600 rupees", "500 to 600 rupees"),  # no "rupees rupees" across the range
        ("₹500-1 lakh", "500 to 1 lakh rupees"),
        # a dash used as a pause is no range
        ("₹500 - 2 people", "500 rupees - 2 people"),
        ("Pay ₹500—2 days left", "Pay 500 rupees—2 days left"),
        # Indian grouping and plain grouped numbers
        ("about 2,50,00,000 people", "about 2 crore 50 lakh people"),
        ("10,000 steps", "10000 steps"),
        # phone numbers digit by digit, but not years, ranges or amounts
        ("Call 9876543210", "Call 9 8 7 6 5 4 3 2 1 0"),
        ("+91 98765 43210", "plus 9 1 9 8 7 6 5 4 3 2 1 0"),
        ("98765-43210", "9 8 7 6 5 4 3 2 1 0"),  # dashed, still digit by digit
        ("from 2020 - 2025", "from 2020 - 2025"),
        ("in 2026", "in 2026"),
        # clock times
        ("Meet at 10:30 AM.", "Meet at 10 30 AM."),
        ("at 10:00 pm", "at 10 pm"),
        ("by 9:05", "by 9 oh 5"),
        ("at 18:00", "at 18 o'clock"),
        # fractions, units, hash numbers
        ("1/2 cup sugar", "half cup sugar"),
        ("3/4 done", "three quarters done"),
        # whole number + fraction before the plain fraction, else "2 1/2" would be "2 half"
        ("2 1/2 cups", "2 and a half cups"),
        ("1 1/2 hours", "1 and a half hours"),
        ("5 km away", "5 kilometres away"),
        ("2kg aata", "2 kilos aata"),
        ("#1 fan", "number 1 fan"),
        ("It's 1 km away.", "It's 1 kilometre away."),
        ("Wait 1 min.", "Wait 1 minute."),
        ("Back in 1 hr.", "Back in 1 hour."),
        ("1 GB left", "1 gigabyte left"),
        ("11 km", "11 kilometres"),
        ("21 km", "21 kilometres"),
        ("1.1 km", "1.1 kilometres"),
        ("1.5 km", "1.5 kilometres"),
        ("0 km", "0 kilometres"),
        # left alone: things the front end already reads well
        ("the 3rd time", "the 3rd time"),
        ("50% off", "50% off"),
        ("It's 2.5 lakh.", "It's 2.5 lakh."),
        ("Kal 10 baje milte hain", "Kal 10 baje milte hain"),
        ("km is short for kilometre", "km is short for kilometre"),  # a unit only after a number
        ("Oh, nice! Let's go.", "Oh, nice! Let's go."),
    ],
)
def test_english_and_hinglish(text, said):
    assert n(text) == said


@pytest.mark.parametrize(
    "text, said",
    [
        ("₹500 दे दो।", "500 रुपये दे दो।"),
        ("₹2 लाख रुपये चाहिए।", "2 लाख रुपये चाहिए।"),
        ("मेरे पास ₹1,50,000 हैं।", "मेरे पास 1 लाख 50000 रुपये हैं।"),
        ("₹500-600 लगेंगे", "500 से 600 रुपये लगेंगे"),
        ("₹500-600 रुपये लगेंगे।", "500 से 600 रुपये लगेंगे।"),  # no "रुपये रुपये" across the range
        ("₹500 — 2 लोग", "500 रुपये — 2 लोग"),  # a pause, no range
        ("2.5 लाख रुपये।", "ढाई लाख रुपये।"),
        ("1.5 किलो", "डेढ़ किलो"),
        ("3.75 प्रतिशत", "3 दशमलव 7 5 प्रतिशत"),
        ("1/2 कप चीनी।", "आधा कप चीनी।"),
        ("2 1/2 कप", "2 और आधा कप"),  # whole + fraction reads as "… और आधा …"
        ("5 km दूर है।", "5 किलोमीटर दूर है।"),
        ("10:30 बजे मिलते हैं।", "10 बजकर 30 मिनट मिलते हैं।"),
        ("मीटिंग 4:15 पर है।", "मीटिंग 4 बजकर 15 मिनट पर है।"),
        ("रात 9:00 बजे।", "रात 9 बजे।"),
        ("नंबर है 9876543210।", "नंबर है 9 8 7 6 5 4 3 2 1 0।"),
        ("#1 दोस्त", "नंबर 1 दोस्त"),
        ("मुझे 3 चाहिए।", "मुझे 3 चाहिए।"),  # plain numbers: espeak reads them already
        ("अरे वाह!", "अरे वाह!"),
    ],
)
def test_devanagari_hindi(text, said):
    assert n(text) == said


def test_the_pipeline_speaks_the_normalised_text_but_captions_what_she_wrote():
    import asyncio

    from hikari_core.engines import Engines
    from hikari_core.engines.mock import MockLLM, MockSTT, MockTTS
    from hikari_core.pipeline import Turn

    class Recording(MockTTS):
        said: list[str] = []

        def synthesize(self, text, language, voice=None):
            self.said.append(text)
            return super().synthesize(text, language, voice)

    tts = Recording()
    frames: list[tuple[str, dict]] = []

    async def emit(t, p):
        frames.append((t, p))

    turn = Turn(Engines(stt=MockSTT(), llm=MockLLM(reply="It costs ₹500."), tts=tts), emit, "t", [])
    asyncio.run(turn.run_text("price?"))
    assert tts.said == ["It costs 500 rupees."]
    chunk = next(p for t, p in frames if t == "tts.chunk")
    assert chunk["text"] == "It costs ₹500."
    assert turn.result.spoken[0].text == "It costs ₹500."
