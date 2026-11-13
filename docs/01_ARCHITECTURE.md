# 01_ARCHITECTURE.md — System Topology & Memory Architecture (Benglish)

Ei document-e amra **SNIPER v2** er technical architecture, network design, ar memory optimization technique gulo ekdom deeply bujhbo.

---

## 1. Keno 2-Node VPS Architecture?

Amader system duto 1GB RAM Ubuntu VPS-e cholche:
1. **VPS A (Core Node):** Fast streaming data handle kore, heavy mathematical calculations kore.
2. **VPS B (Gate Node):** Risk guard, Veto Engine, SQLite Database, ar Telegram alerts handle kore.

### Duto Node-e Bhag Korar Karone Ki Shubidha?
- **Fault Isolation (Firewall Protection):** Jodi VPS A-te Binance WebSocket er heavy tick traffic-er jonno CPU spike kore, VPS B (jeta amader risk ar trade track korche) tar upor kono effect porbe na!
- **Zero Single Point of Failure:** Risk engine ar Execution engine alada thakar karone system kokhono uncontrolled loop-e porbe na.
- **Ultra-Lightweight Footprint:** Shob milay protiti node-e RAM usage strictly **150MB theke 250MB** er moddhe thake (Soft ceiling: 280MB, Hard kill: 300MB).

---

## 2. Network & Message Bus (NATS Core vs JetStream)

Amader internal communication hoy **NATS Message Bus** er maddhome (Subject-based publish/subscribe architecture).

### NATS Core vs JetStream er Strict Separation:
Section 1.7 of `RESEARCH_AND_OPTIMIZATION_REPORT.md` onushare:
1. **High-Frequency Ticks on Core NATS (No JetStream):**
   - Binance futures theke protek second-e hajaro tick data ashe (`v2.tick.>`, `v2.depth.>`).
   - Ei tick gulo amra **Core NATS (In-Memory Pub/Sub)** diye pass kori, JetStream-e store kori na!
   - Keno? JetStream-e tick store korle 1GB RAM-er VPS matro koyek ghontay disk buffer ba RAM fill hoye OOM crash korbe. Core NATS-e memory footprint matro 12-15MB!
2. **Durable Events on JetStream:**
   - Shudhu matro jeta amader loss theke banchate dorkar seta JetStream-e thake:
     - `v2.signal` (Generated trading candidates)
     - `v2.veto` (Veto gate decisions)
     - `v2.trade.event` (Trade Entry, TP1, TP2, Stop Loss events)
     - `v2.risk.ledger` (Position ledger updates)
   - Ei event gulo JetStream disk storage-e safe thake jate system reboot holeo trade state harie na jaay.

### AutoSSH Tunnel (Port 4222 Forwarding):
Oracle Cloud-e VPS-er internal port security block thake. Tai VPS B theke VPS A-te NATS connect korar jonno amra ekta unbreakable **AutoSSH systemd service** (`nats-tunnel.service`) use kori:
```bash
# AutoSSH command running on VPS B:
autossh -M 0 -N -o "ServerAliveInterval 30" -o "ServerAliveCountMax 3" -L 4222:127.0.0.1:4222 trader@<VPS_A_IP>
```
Ei tunnel-ta 24 ghonta port 4222-ke VPS B-te `localhost:4222` hishebe forward kore rakhe. Network disconnect hole AutoSSH 5 second-er moddhe automatically reconnect kore!

---

## 3. Strict Memory Architecture (< 300MB RAM Budget)

Python-e trading bot bananor shomoy shobcheye boro shomoshya holo **Memory Leaks** ar **Garbage Collection (GC) latency spikes**. SNIPER v2-te amra institutional HFT techniques use kore RAM strictly **< 280MB** rakhi:

### A. Python GC Freezing (`gc.freeze()`)
Jokhon Python start hoy, standard library, `numpy`, `msgspec`, `structlog` shob memory-te load hoy.
- Normal Python-e GC protiti cycle-e ei lakh lakh static objects scan kore CPU waste kore.
- SNIPER v2 startup-er shomoy `MemoryManager.init_memory_optimizations()` call kore shob static objects-ke **Permanent Generation**-e push kore dey:
```python
import gc
gc.collect()   # Clean up import garbage
gc.freeze()    # Pin all base objects permanently! GC will never scan them again!
gc.set_threshold(1000, 12, 12)  # High Gen0 threshold, slow Gen1/Gen2
```
Fole GC scan time 95% kome jaay ar memory fragmentation bondho hoy!

### B. Zero Heavy Libraries (Strict Ban on Pandas)
- `pandas` memory-te 5x theke 10x overhead toiri kore.
- Tai amader system-e **PANDAS 100% PROHIBITED**.
- Shob tabular operations `polars` ba pure `numpy.float32` arrays diye kora hoy.
- Serialisation hoy `msgspec` diye, jeta JSON ba Pickle theke **10x theke 50x fast** ar zero RAM waste kore.

### C. Fast Object Pooling (`ObjectPool[T]`)
Section 1.7 onushare, hajaro `Tick` ba `MarkPrice` objects bar bar create ar destroy korle memory fragment hoy.
- Amra `edge/common/memory.py`-te generic `ObjectPool[T]` implement korechi.
- Message ashar por pool theke object neowa hoy, processing sheshe pool-e ferot dewa hoy (`acquire()` / `release()`).
- No new memory allocations in steady state!

### D. Bounded Deques (Ring Buffers)
Kono list open-ended bhabe grow kore na. Shob price history `collections.deque(maxlen=N)` diye fixed kora:
- 1-minute bars: maxlen = 300 (~5 ghonta)
- Tick buffer: maxlen = 1000
- 1000 cross korle purono data automatically drop hoye jaay. RAM kokhono bare na!

---

## 4. The 5 Fail-Closed Safety Axioms

Amader code architecture 5-ti kothin niyom (Axioms) mene chole:

| Axiom | Rule | Logic |
|---|---|---|
| **A1** | **No Private Keys on VPS** | Bot-er kache kono withdrawal rights nei. Hack holeo fund 100% safe. |
| **A2** | **Fail-Closed on Uncertainty** | Jodi market data staled hoy (> 3.0 sec) ba kono calculation crash kore, output holo `NO_SIGNAL` ba `VETO`. Kono trade hobe na. |
| **A3** | **Single Truth State Machine** | Protiti trade-er ektai state thake (`PENDING` -> `FILLED` -> `TP1_HIT` -> `CLOSED`). Duplicate position impossible. |
| **A4** | **RAM Guard Circuit Breaker** | RSS Memory 280MB cross korle warning alert jabe; 300MB touch korle system safely halt korbe (OOM swap freeze bondho korte). |
| **A5** | **Zero Division & Lookahead Proof** | Shob math function safe denominator (`eps = 1e-9`) use kore. Kono future bar indicator-e use kora hoy na. |

---
*Next: Read [docs/02_AGENTS_GUIDE.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/02_AGENTS_GUIDE.md) to understand the 9 Cognitive Agents.*
