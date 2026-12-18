# saudebot: contenido educativo de salud para TikTok (Brasil)

Sistema autónomo que se ejecuta en **GitHub Actions** (gratis, sin depender de tu computadora ni de Claude):

1. Investiga tendencias en Brasil (Google Trends RSS, Agência Brasil Saúde, OMS) y revisiones en PubMed.
2. Elige un tema de `config/topics.yaml` (cada uno con datos y fuentes médicas confiables), evitando repetirlo durante 20 días.
3. Escribe guion, título, descripción y hashtags en pt-BR con **Gemini** (cuota gratuita).
4. Valida en dos capas: reglas fijas (promesas, ventas, medicamentos de marca, números inventados, duplicados) y una revisión médica y de políticas hecha por IA. Si hay dudas, no publica.
5. Genera la narración con **Piper** (voz local gratuita, sin cuota) y la transcribe con **faster-whisper** para medir su calidad.
6. Descarga clips con licencia libre de **Pexels** o, si no los hay, crea un fondo original.
7. Edita con **FFmpeg** en formato 1080×1920, con subtítulos profesionales, título y aviso médico.
8. Lo entrega según `publishing.mode` y borra todos los archivos temporales.
9. Registra el resultado en `data/history.jsonl` (sin videos) y los errores en `data/errors.jsonl`.

## Modos de publicación (`config/config.yaml` → `publishing.mode`)
| modo | qué hace | requisitos |
|---|---|---|
| `off` | genera y valida, no entrega nada | ninguno |
| `artifact` | deja el video 2 días como artefacto del workflow para publicarlo a mano | ninguno |
| `inbox` (**actual**) | lo envía como borrador a tu TikTok y crea un aviso en GitHub con la descripción lista para copiar; tú tocas "Publicar". Sin credenciales de TikTok, deja el video como artefacto | app de TikTok for Developers con `video.upload` |
| `direct` | publicación directa | app **auditada** para que sea pública; sin auditar solo `SELF_ONLY` |

## Frecuencia
Edita `schedule.slots` (hora de Brasília). El cron corre cada hora y solo trabaja si hay un horario pendiente.

## Secrets (Settings → Secrets and variables → Actions)
| Secret | Para qué | Obligatorio |
|---|---|---|
| `GEMINI_API_KEY` | guion y validación (clave de un proyecto **sin facturación**) | sí |
| `PEXELS_API_KEY` | clips de fondo | no (sin ella usa un fondo generado) |
| `TIKTOK_CLIENT_KEY`, `TIKTOK_CLIENT_SECRET`, `TIKTOK_REFRESH_TOKEN` | modos `inbox`/`direct` | solo en esos modos |
| `SECRETS_PAT` | regrabar el refresh token, que TikTok cambia en cada uso | solo en esos modos |

## Comandos
```bash
python -m saudebot run --offline --mode off     # prueba local sin IA ni red
python -m saudebot status                        # pausas, uso de cuotas y últimas ejecuciones
pytest -q
```

## Límites de costo
- Gemini: tope propio de 12 llamadas/día y 5 por ejecución. Ante un HTTP 429 se pausa hasta el reinicio de la cuota (medianoche del Pacífico). Con una clave sin facturación **no es posible generar cargos**.
- Pexels: tope propio de 3.000 solicitudes/mes (el límite gratuito es 20.000).
- GitHub Actions: en un repositorio privado son ~1.300 de los 2.000 min/mes gratuitos; en uno público no tiene límite.
- Piper, faster-whisper, FFmpeg, PubMed y los RSS son gratuitos y no tienen cuota.
