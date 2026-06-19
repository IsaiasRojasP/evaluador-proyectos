# Evaluador de Proyectos — Corrector Asistido por IA para Proyectos Computacionales de Física Moderna

Herramienta para la evaluación automatizada y asistida de proyectos computacionales (notebooks Jupyter + informes PDF) de física moderna, con análisis de código fuente, verificación visual y retroalimentación constructiva.

## Características principales

- **Evaluación por criterios** — Analiza 5 criterios: correctitud física, interpretación fenomenológica, calidad interactiva/visualizaciones, calidad del código e informe
- **Análisis de código fuente** — Extrae celdas relevantes del notebook por criterio usando keywords específicas (Planck, Balmer, Compton, efecto túnel, etc.)
- **Verificación visual crítica** — Contrasta reportes del docente con el código real para detectar discrepancias entre lo que se dice y lo que el código puede producir
- **Doble penalización** — Evita descontar dos veces por el mismo error en criterios distintos; aísla fallos de forma justa
- **Calibración histórica** — Carga correcciones previas del mismo grupo y otros grupos para mantener consistencia entre evaluaciones
- **Chat interactivo** — Ajusta calificaciones mediante comandos conversacionales (`REPORTE`, `LISTO`)
- **Cancelación en caliente** — Detiene la evaluación entre criterios sin perder progreso
- **Timeout visible** — Muestra mensajes claros cuando el modelo tarda demasiado

## Instalación

```bash
pip install PyMuPDF requests unidecode
```

## Uso

```bash
python evaluador_proyectos_v6.py
```

1. Configura el entorno del LLM (local LM Studio / Ollama o API remota)
2. Carga los archivos: notebook (.ipynb), informe PDF y calibraciones previas
3. Presiona **EVALUAR CRITERIOS** para iniciar la evaluación automática
4. Ajusta calificaciones en el chat si es necesario
5. Escribe `REPORTE` para visualizar el borrador o `LISTO` para finalizar

## Criterios de evaluación (100 pts)

| Criterio | Máximo | Descripción |
|----------|--------|-------------|
| C1 | 25 pts | Correctitud física y análisis matemático (ecuaciones, ajuste numérico, cuantización) |
| C2 | 30 pts | Interpretación fenomenológica (Balmer, Compton, efecto túnel, dualidad onda-partícula) |
| C3 | 20 pts | Calidad interactiva y visualizaciones (animaciones, widgets, rendering espectral) |
| C4 | 10 pts | Calidad del código (modular, DRY, estandarización, sin RuntimeWarnings) |
| C5 | 15 pts | Informe y Estructura (resumen, síntesis, referencias cruzadas, declaración IA) |

## Archivos de historial compatibles

El sistema carga automáticamente correcciones previas en formato:
- **JSON** — archivo exportado por una sesión anterior del evaluador
- **TXT** — formato con criterios, puntajes y justificaciones extraíbles por regex

## Licencia

Este proyecto está licenciado bajo la [GPLv3](LICENSE). Cualquier derivación debe mantener esta licencia y el aviso de copyright original.
