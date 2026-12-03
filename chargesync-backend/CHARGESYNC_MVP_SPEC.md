# ChargeSync MVP Specification & Math Reference (`TX-ELE-03`)

## 1. Electrical & Energy Equations (`app/engine/policies.py`)

For an EV session with battery capacity $C$ (kWh), current SoC $s_{\text{cur}}$ (%), target SoC $s_{\text{tgt}}$ (%), and charger power cap $P_{\max}$ (kW):

1. **Required Energy (kWh):**
   $$E_{\text{req}} = \max\!\left(0,\; \frac{s_{\text{tgt}} - s_{\text{cur}}}{100} \cdot C\right)$$

2. **Remaining Time (hours):**
   $$T_{\text{rem}} = \max\!\left(0,\; \frac{t_{\text{deadline}} - t_{\text{now}}}{3600}\right)$$

3. **Available Site EV Power Budget (kW):**
   $$P_{\text{eff\_limit}} = \max(0,\; P_{\text{feeder\_limit}} - P_{\text{safety\_margin}})$$
   $$P_{\text{avail}} = \max(0,\; P_{\text{eff\_limit}} - P_{\text{building}})$$

4. **Feasibility Check:**
   An EV is feasible if $E_{\text{req}} \le \epsilon$ or $T_{\text{rem}} > 0 \text{ and } P_{\max} \cdot T_{\text{rem}} + \epsilon \ge E_{\text{req}}$.

5. **Energy Delivered & SoC Update over tick $\Delta t = \text{dt\_minutes}/60$ (hours):**
   $$E_{\text{deliv}} = \min\!\left(E_{\text{req}},\; P_{\text{alloc}} \cdot \Delta t \cdot \eta\right), \quad s_{\text{new}} = \min\!\left(100,\; s_{\text{tgt}},\; s_{\text{cur}} + \frac{E_{\text{deliv}}}{C} \cdot 100\right)$$

---

## 2. Trust, Urgency, Fairness & Deadline Enforcement

### Trust Score (`compute_trust_score`)
Tracks driver departure reliability across sessions ($R$: reliable, $L$: late, $U$: unverified):
$$\text{trust} = \text{clamp}\!\left(\frac{R + 4.0}{R + 1.5\,L + 0.5\,U + 5.0},\; 0.20,\; 1.00\right)$$
- New driver ($R=0, L=0, U=0$): $\text{trust} = 0.80$.
- Reliable departure ($\le \text{deadline} + 10\text{ min}$, verified): increases trust toward `1.00`.
- Late departure ($> \text{deadline} + 10\text{ min}$, verified): decreases trust with weight `1.5`.
- Unverified departure (force-closed / timeout): mild decrease with weight `0.5`.

### Urgency (`compute_urgency`)
$$U = \begin{cases} 0.0 & E_{\text{req}} \le \epsilon \\ 2.0 & T_{\text{rem}} \le 0 \text{ and } E_{\text{req}} > \epsilon \\ \min\!\left(\dfrac{E_{\text{req}} / T_{\text{rem}}}{P_{\max}},\; 2.0\right) & \text{otherwise} \end{cases}$$

### Fairness Anti-Starvation Bonus (`compute_fairness_bonus`)
Let $w$ be consecutive intervals where an EV still needed energy ($E_{\text{after}} > \epsilon$) and received $P_{\text{alloc}} < 0.5\text{ kW}$:
$$F = \min(w,\; 10) \times 0.08$$
Receiving $\ge 0.5\text{ kW}$ resets $w \leftarrow 0$.

### Composite Priority & Two-Tier Deadline Enforcement (`proposed`)
- **Tier 0 (Valid Deadline):** $t_{\text{now}} < t_{\text{deadline}}$ and not expired:
  $$\text{priority} = (U + F) \times \text{trust}$$
- **Tier 1 (Expired Deadline):** $t_{\text{now}} \ge t_{\text{deadline}}$ while $E_{\text{req}} > \epsilon$:
  $$\text{priority} = (U + F) \times \text{trust} \times 0.05$$
  Tier 0 EVs are always allocated before Tier 1 EVs. Revising the deadline to a future timestamp clears `deadline_expired` and restores the session to Tier 0.

---

## 3. Golden 4-EV Worked Example

Given $P_{\text{feeder\_limit}} = 40\text{ kW}$, $P_{\text{building}} = 20\text{ kW} \implies P_{\text{avail}} = 20\text{ kW}$, $\Delta t = 15\text{ min}$, and 4 EVs with $P_{\max} = 10\text{ kW}$:

| EV | Need (kWh) | $T_{\text{rem}}$ (h) | Urgency $U$ | Wait $w$ | Fairness $F$ | Trust | Expired | Priority (`proposed`) | `proposed` Alloc |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **EV-C** | 8.0 | 2.0 | 0.40 | 6 | 0.48 | 0.85 | No (Tier 0) | $(0.40+0.48)\times 0.85 = 0.748$ | **10.0 kW** |
| **EV-A** | 15.0 | 2.0 | 0.75 | 0 | 0.00 | 0.90 | No (Tier 0) | $(0.75+0.00)\times 0.90 = 0.675$ | **10.0 kW** |
| **EV-B** | 15.0 | 2.0 | 0.75 | 0 | 0.00 | 0.30 | No (Tier 0) | $(0.75+0.00)\times 0.30 = 0.225$ | **0.0 kW** |
| **EV-D** | 10.0 | 0.0 | 2.00 | 0 | 0.00 | 0.80 | Yes (Tier 1) | $2.00\times 0.80\times 0.05 = 0.080$ | **0.0 kW** |

Contrast with baselines on the exact same snapshot:
- `basic_urgency` gives **10.0 kW** to expired **EV-D** ($U=2.0$) and splits remaining **10.0 kW** to **EV-A** ($U=0.75$), starving waiting **EV-C**.
- `uncoordinated` draws **40.0 kW** EV load + **20.0 kW** building load = **60.0 kW**, causing a **20.0 kW** feeder breach!

---

## 4. Extension Hooks (`app/engine/hooks.py`)

Pass a custom `HookBundle` into `strategy.schedule(tick_input, hooks=...)` or `run_schedule_tick(..., hooks=...)`:
- **`LoadProvider`:** Swap `DefaultLoadProvider` for a LightGBM / ARIMA building load forecaster.
- **`TariffHook`:** Swap `DefaultTariffHook` for Time-of-Day + feeder-stress dynamic tariff slabs.
- **`SafetyGuardHook`:** Swap `DefaultSafetyGuardHook` for 3-phase imbalance checks and sub-second hardware relay limits.
- **`ChargerActuator`:** Swap `VirtualChargerActuator` for an ESP32 MQTT/serial bridge or OCPP 1.6J/2.0.1 `SetChargingProfile` dispatcher.
