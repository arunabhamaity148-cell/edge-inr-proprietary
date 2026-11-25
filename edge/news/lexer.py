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
# Contextual regex for halt / halted:
# Must be paired with financial, exchange, trading, network, blockchain, or operations context.
HALT_CONTEXT_PATTERN: Final[str] = (
    r"(?:(?:trading|exchange|market|network|chain|blockchain|node|withdrawal|deposit|transfer|operations?)\s+(?:temporarily\s+)?(?:halts?|halted)"
    r"|(?:halts?|halted)\s+(?:trading|withdrawals?|deposits?|transfers?|operations?|by\s+(?:regulators?|sec|cftc|authorities))"
    r"|(?:trading|exchange|network|blockchain|chain)\s+halt"
    r"|(?:trading|withdrawals?|deposits?|network|blockchain)\s+(?:is|are|were|been|has\s+been)\s+halted)"
)

# Contextual regex for lawsuit / sued:
# Must be paired with regulatory, financial, legal authority, crypto entity, or fraud context.
LAWSUIT_CONTEXT_PATTERN: Final[str] = (
    r"(?:(?:sec|cftc|doj|fca|finra|regulators?|attorney\s+general|prosecutors?)\s+(?:lawsuit|charges|sues|sued)"
    r"|(?:lawsuit|sued)\s+by\s+(?:the\s+)?(?:sec|cftc|doj|fca|finra|regulators?|authorities|investors?|creditors?)"
    r"|(?:class\s+action|securities|fraud|aml|racketeering|investor)\s+lawsuit"
    r"|(?:crypto|bitcoin|ethereum|btc|eth|binance|coinbase|kraken|coindcx|tether|ripple|ftx|exchange|token|protocol)\s+(?:[a-z0-9_\-]+\s+){0,3}(?:lawsuit|sued)"
    r"|(?:sued|lawsuit)\s+(?:for|alleging|over)\s+(?:fraud|securities|unregistered|aml|scam|misleading|wash\s+trading))"
)

# Contextual regex for corporate/exchange/fund liquidation (not normal futures trading liquidations)
LIQUIDATION_CONTEXT_PATTERN: Final[str] = (
    r"(?:(?:exchange|broker|lender|custodian|fund|firm|company|issuer|protocol|platform|bankrupt(?:cy)?|insolvent|court|forced)\s+(?:[a-z0-9_\-]+\s+){0,2}liquidat(?:e[ds]?|ing|ion)"
    r"|liquidat(?:e[ds]?|ing|ion)\s+(?:proceedings|order|trust|estate|of\s+(?:exchange|lender|custodian|fund|firm|company|assets|treasury))"
    r"|(?:enter(?:s|ed)?|file[ds]?|face[ds]?|ordered\s+into|placed\s+in(?:to)?)\s+liquidat(?:ion|ing))"
)

CRITICAL_ADVERSE_REGEX: Final[re.Pattern] = re.compile(
    r"\b(hack|hacked|exploit|exploited|bridge hack|bridge exploit|bridge drain|drain|drained|depeg|de-peg|"
    r"freeze|frozen|insolvent|insolvency|bankrupt|bankruptcy|delist|delisted|"
    r"sec charges|sec sues|sanction|ofac|rug|rugpull|withdrawal paused|paused withdrawals|"
    r"investigation|arrested|subpoena|breach)\b|"
    rf"\b{HALT_CONTEXT_PATTERN}\b|"
    rf"\b{LAWSUIT_CONTEXT_PATTERN}\b|"
    rf"\b{LIQUIDATION_CONTEXT_PATTERN}\b",
    re.IGNORECASE,
)

BULLISH_KEYWORDS: Final[re.Pattern] = re.compile(
    r"\b(etf approved|approval|reserve asset|legal tender|institutional inflow|"
    r"rate cut|partnership|record high)\b",
    re.IGNORECASE,
)

ASSET_PATTERNS: Final[dict[str, re.Pattern]] = {
    "BCH": re.compile(r"\b(bch|bitcoin\s+cash)\b", re.IGNORECASE),
    "BTC": re.compile(r"\b(btc|bitcoin)\b", re.IGNORECASE),
    "ETH": re.compile(r"\b(eth|ethereum)\b", re.IGNORECASE),
    "SOL": re.compile(r"\b(sol|solana)\b", re.IGNORECASE),
    "XRP": re.compile(r"\b(xrp|ripple)\b", re.IGNORECASE),
    "DOGE": re.compile(r"\b(doge|dogecoin)\b", re.IGNORECASE),
    "LINK": re.compile(r"\b(link|chainlink)\b", re.IGNORECASE),
    "ADA": re.compile(r"\b(ada|cardano)\b", re.IGNORECASE),
    "XAU": re.compile(r"\b(xau|xauusdt|gold|paxg|xaut)\b", re.IGNORECASE),
    "BNB": re.compile(r"\b(bnb|binance coin)\b", re.IGNORECASE),
    "UNI": re.compile(r"\b(uni|uniswap)\b", re.IGNORECASE),
    "AAVE": re.compile(r"\b(aave)\b", re.IGNORECASE),
    "LTC": re.compile(r"\b(ltc|litecoin)\b", re.IGNORECASE),
    "AVAX": re.compile(r"\b(avax|avalanche)\b", re.IGNORECASE),
    "NEAR": re.compile(r"(?:\bNEAR\b|\b(?i:near\s+protocol|nearusdt)\b)"),
    "USDT": re.compile(r"\b(usdt|tether)\b", re.IGNORECASE),
    "USDC": re.compile(r"\b(usdc|circle)\b", re.IGNORECASE),
}

DIRECTIONAL_BULLISH_REGEX: Final[re.Pattern] = re.compile(
    r"\b(rally|surge|gain|gains|breakout)\b",
    re.IGNORECASE,
)

DIRECTIONAL_BEARISH_REGEX: Final[re.Pattern] = re.compile(
    r"\b(drop|drops|fall|falls|slip|slips|decline|declines|selloff)\b",
    re.IGNORECASE,
)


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
        if DIRECTIONAL_BULLISH_REGEX.search(text):
            return SentimentResult(
                impact="directional",
                polarity=0.40,
                asset=detected_asset,
                is_structural_adverse=False,
            )
        elif DIRECTIONAL_BEARISH_REGEX.search(text):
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
