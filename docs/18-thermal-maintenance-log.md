# Log de Manutenção Térmica e Curva de Temperatura

Registro cronológico das temperaturas medidas no **Samsung 550P5C (`samsung-server`)** e no **ThinkPad (Omarchy)** antes e depois de manutenções físicas (troca de pasta térmica / limpeza), para acompanhar degradação ao longo do tempo.

---

## 1. Samsung 550P5C (`samsung-server` · Core i7-3630QM + dGPU `nouveau`)

> **Observação de hardware:** o Samsung 550P5C compartilha o *heatpipe* entre a CPU (i7-3630QM, 45W TDP) e a dGPU NVIDIA (`nouveau-pci-0100`, ~59 °C em idle). Limites do watchdog (`health.py`): `cpu_warn = 80 °C` · `cpu_crit = 90 °C`.

| Data | Evento / Contexto | `x86_pkg_temp` (idle) | `Package id 0` / Cores | `acpitz` | dGPU (`nouveau`) | Picos observados | Notas |
|---|---|---:|---:|---:|---:|---:|---|
| 2026-12-27 | Baseline pré-manutenção (pasta original/antiga) | **79–80 °C** | ~80 °C | 70 °C | — | **89.0 °C** (madrugada 28/12) | 6 alertas `cpu-hot` (`cpu_warn`) durante fila Gofile + backups + Jellyfin |
| 2026-12-29 16:12 | **Pós-troca de pasta térmica** (`up 9 min`, load `0.14`) | **71.0 °C** *(−8 a −9 °C)* | **75.0 °C** (`71–75 °C`) | **62–71 °C** | **59.0 °C** | *(acompanhar próxima madrugada)* | Queda imediata de ~8–9 °C; saiu da zona de alerta constante de 80 °C |

---

## 2. ThinkPad (Omarchy · estação de trabalho)

| Data | Evento / Contexto | `Package id 0` | Cores | Chassis (`acpitz`) | Ventoinha (`fan1`) | NVMe | Consumo |
|---|---|---:|---:|---:|---:|---:|---:|
| 2026-12-29 16:03 | **Pós-troca de pasta térmica** (load `0.76`) | **56.0 °C** | **51–56 °C** | **42.0 °C** | **0 RPM** (passivo) | **35.9 °C** | 6.95 W |

---

## Como registrar uma nova medição no futuro

No Samsung Server:
```bash
ssh brina@192.168.2.107 "uptime; sensors; for z in /sys/class/thermal/thermal_zone*; do echo \$(cat \$z/type): \$(cat \$z/temp); done"
```

No ThinkPad (local):
```bash
uptime && sensors
```
