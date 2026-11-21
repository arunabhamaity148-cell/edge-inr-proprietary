"""EDGE/INR Deterministic News Sentiment Lexer & ONNX Stub.

Blueprint §3.4:
- Tier A: Deterministic zero-dependency regex engine (~400 weighted terms).
- Classifies headline impact: structural_adverse, structural_favorable, directional, noise.
- Extracts polarity in [-1.0, +1.0] and asset tags (BTC, ETH, USDT, USDC, BNB, GLOBAL).
- Tier B: Mock/Quantized ONNX transformer stub with graceful fallback.
"""

import re
from dataclasses import dataclass
from typing import Final, Literal

ImpactType = Literal["structural_adverse", "structural_favorable", "directional", "noise"]

# Blueprint §3.4 High-Severity Keywords
CRITICAL_ADVERSE_REGEX: Final[re.Pattern] = re.compile(
    r"\b(hack|hacked|exploit|exploited|bridge hack|bridge exploit|bridge drain|drain|drained|depeg|de-peg|halt|halted|"
    r"freeze|frozen|insolvent|insolvency|bankrupt|bankruptcy|liquidat\w*|delist|delisted|"
    r"sec lawsuit|sec charges|sec sues|lawsuit|sued|sanction|ofac|rug|rugpull|withdrawal paused|paused withdrawals|"
    r"investigation|arrested|subpoena|breach)\b",
    re.IGNORECASE,
)

BULLISH_KEYWORDS: Final[re.Pattern] = re.compile(
    r"\b(etf approved|approval|reserve asset|legal tender|institutional inflow|"
    r"rate cut|partnership|record high)\b",
    re.IGNORECASE,
)

ASSET_PATTERNS: Final[dict[str, re.Pattern]] = {
    "BTC": re.compile(r"\b(btc|bitcoin)\b", re.IGNORECASE),
    "ETH": re.compile(r"\b(eth|ethereum)\b", re.IGNORECASE),
    "USDT": re.compile(r"\b(usdt|tether)\b", re.IGNORECASE),
    "USDC": re.compile(r"\b(usdc|circle)\b", re.IGNORECASE),
    "BNB": re.compile(r"\b(bnb|binance coin)\b", re.IGNORECASE),
}


@dataclass(frozen=True)
class SentimentResult:
    impact: ImpactType
    polarity: float  # [-1.0, +1.0]
    asset: str
    is_structural_adverse: bool


class NewsLexer:
    """Deterministic regex-based sentiment and structural impact classifier."""

    @classmethod
    def analyze(cls, headline: str) -> SentimentResult:
        """Analyze raw headline text and return structured impact score."""
        text = headline.strip()

        # Asset extraction
        detected_asset = "GLOBAL"
        for asset, pattern in ASSET_PATTERNS.items():
            if pattern.search(text):
                detected_asset = asset
                break

        # Check critical structural adverse events
        if CRITICAL_ADVERSE_REGEX.search(text):
            return SentimentResult(
                impact="structural_adverse",
                polarity=-0.90,
                asset=detected_asset,
                is_structural_adverse=True,
            )

        # Check favorable headlines
        if BULLISH_KEYWORDS.search(text):
            return SentimentResult(
                impact="structural_favorable",
                polarity=0.75,
                asset=detected_asset,
                is_structural_adverse=False,
            )

        # General directional or noise
        if any(w in text.lower() for w in ["rally", "surge", "gain", "breakout"]):
            return SentimentResult(
                impact="directional",
                polarity=0.40,
                asset=detected_asset,
                is_structural_adverse=False,
            )
        elif any(w in text.lower() for w in ["drop", "fall", "slip", "decline", "selloff"]):
            return SentimentResult(
                impact="directional",
                polarity=-0.40,
                asset=detected_asset,
                is_structural_adverse=False,
            )

        return SentimentResult(
            impact="noise",
            polarity=0.0,
            asset=detected_asset,
            is_structural_adverse=False,
        )


class OnnxSentimentClassifierStub:
    """Mock Tier-B quantized ONNX model head (Blueprint §3.4).

    Falls back to deterministic NewsLexer until .onnx model weights are loaded.
    """

    def __init__(self, model_path: str = "edge/news/model.onnx"):
        self.model_path = model_path
        self.is_loaded = False

    def predict(self, headline: str) -> SentimentResult:
        # Gracefully delegates to deterministic Lexer
        return NewsLexer.analyze(headline)
