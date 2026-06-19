"""
evaluador_fis3149_v6.py · v6.0 (Cancelación + Visibilidad de Proceso + Robustez de Timeout)
Evaluador Iterativo con IA – FIS3149 Proyecto 2: Mecánica Cuántica Computacional

Mejoras sobre v5:
  6. Botón DETENER/CANCELAR: Interrumpe la evaluación entre criterios sin congelar la UI.
  7. Evaluación encadenada ítem a ítem: En lugar de un loop monolítico en un worker
     (que bloqueaba la cancelación), cada criterio lanza su propio hilo y programa el
     siguiente con after(). Esto permite cancelar entre criterios.
  8. Status label en tiempo real: Muestra "Evaluando C1 (1/5)..." mientras trabaja,
     y "Tiempo de espera agotado" si el modelo tarda demasiado.
  9. Timeout visible: Captura requests.exceptions.Timeout con mensaje claro e informativo
     en la UI en lugar de silenciarse.
 10. _log thread-safe: Verifica el hilo actual antes de escribir en la UI.
 11. Mejor 400 Bad Request: Muestra detalle del error y estimación de tokens enviados.
 12. Restauración de botones: Tras cancelar o finalizar, restaura correctamente todos
     los botones a su estado inicial.
"""

import json
import time
import re
import os
import sys
import threading
import tkinter as tk
import csv
import unicodedata
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, simpledialog, ttk

try:
    import requests
except ImportError:
    print("Instala requests: pip install requests")
    sys.exit(1)

try:
    import unidecode
except ImportError:
    class unidecode:
        @staticmethod
        def unidecode(s):
            replacements = {
                'á': 'a', 'é': 'e', 'í': 'i', 'ó': 'o', 'ú': 'u', 'ñ': 'n', 'ü': 'u',
                'Á': 'A', 'É': 'E', 'Í': 'I', 'Ó': 'O', 'Ú': 'U', 'Ñ': 'N', 'Ü': 'U'
            }
            for k, v in replacements.items():
                s = s.replace(k, v)
            return s

try:
    import fitz  # PyMuPDF
except ImportError:
    fitz = None

# Forzar directorio de ejecución al del script para persistencia
if getattr(sys, 'frozen', False):
    os.chdir(os.path.dirname(sys.executable))
else:
    os.chdir(os.path.dirname(os.path.abspath(__file__)))


# ══════════════════════════════════════════════════════════════════════════════
# 1. MOTOR LOCAL DE CONTINGENCIA (PULIDO ORTOGRÁFICO Y ARTEFACTOS)
# ══════════════════════════════════════════════════════════════════════════════

class LocalAcademicCorrector:
    """Sustituto offline para pulido de texto y remoción de artefactos de LaTeX o codificación."""
    REGLAS_SUSTITUCION = {
        r'´ı': 'í', r'´a': 'á', r'´e': 'é', r'´o': 'ó', r'´u': 'u',
        r'´I': 'I', r'´A': 'Á', r'´E': 'É', r'´O': 'Ó', r'´U': 'Ú',
        r'˜n': 'ñ', r'˜N': 'Ñ',
        r'expl´ıcitamente': 'explícitamente', r't´ecnica': 'técnica',
        r'acad´emico': 'académico', r'gr´afica': 'gráfica',
        r'\bpié\s+de\s+página\b': 'pie de página',
        r'\bjorobas?\b': 'máximos de intensidad',
        r'\bpicos?\s+espectrales\b': 'máximos espectrales',
    }

    @classmethod
    def corregir(cls, texto: str) -> str:
        if not texto:
            return ""
        # Normalización unicode NFC prioritaria para consolidar acentos combinados
        texto = unicodedata.normalize('NFC', texto)
        for patron, reemplazo in cls.REGLAS_SUSTITUCION.items():
            texto = re.sub(patron, reemplazo, texto, flags=re.IGNORECASE)
        texto = re.sub(r'[ \t]{2,}', ' ', texto)
        texto = re.sub(r'\s+([,;\.:\?!\)])', r'\1', texto)
        texto = re.sub(r'([,;\.:\?!\)])(?=[a-zA-ZáéíóúñÁÉÍÓÚÑ])', r'\1 ', texto)
        def _mayuscula_match(m):
            return m.group(1) + m.group(2).upper()
        texto = re.sub(r'(\.\s+)([a-zñáéíóú])', _mayuscula_match, texto)
        return texto.strip()


# ══════════════════════════════════════════════════════════════════════════════
# 2. CONFIGURACIÓN Y PERSISTENCIA
# ══════════════════════════════════════════════════════════════════════════════

class ConfigManager:
    def __init__(self):
        self.config_dir  = Path(".synapse_config")
        self.config_file = self.config_dir / "config_fis3149_p2_sesion.json"
        self._ensure_directory()

    def _ensure_directory(self):
        try:
            self.config_dir.mkdir(exist_ok=True)
        except PermissionError:
            self.config_dir  = Path.cwd()
            self.config_file = self.config_dir / "config_fis3149_p2_sesion.json"

    def guardar(self, config: dict):
        try:
            with open(self.config_file, 'w', encoding='utf-8') as f:
                json.dump(config, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"⚠ Error guardando config: {e}")

    def cargar(self) -> dict:
        try:
            with open(self.config_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return {}


# ══════════════════════════════════════════════════════════════════════════════
# 3. CRITERIOS DE EVALUACIÓN (PROYECTO 2)
# ══════════════════════════════════════════════════════════════════════════════

CRITERIOS_PROYECTO = [
    {
        "id": "C1",
        "nombre": "Correctitud física y análisis matemático",
        "maximo": 25,
        "desc": "Ecuaciones de Planck, ajuste numérico, cuantización y barrera de potencial sin errores físicos.",
        "keywords_ipynb": ["planck", "wien", "stefan", "boltzmann", "fit", "loadtxt", "integrate", "simpson", "trap", "v_0", "e_n", "schrodinger", "schrödinger", "tunel", "túnel", "barrera", "potencial", "transmisión", "reflexión", "continuidad", "frontera", "wavefunction", "psi", "onda"]
    },
    {
        "id": "C2",
        "nombre": "Interpretación fenomenológica",
        "maximo": 30,
        "desc": "Argumentación de los límites, espectro de absorción (Balmer) y la dualidad de la barrera.",
        "keywords_ipynb": ["balmer", "bohr", "compton", "thomson", "clásico", "de broglie", "dualidad", "onda-partícula", "tunel", "stm", "límite", "exponente", "penetración", "atenuación", "clásica", "probabilidad"]
    },
    {
        "id": "C3",
        "nombre": "Calidad interactiva y visualizaciones",
        "maximo": 20,
        "desc": "Animaciones del efecto túnel/Compton dinámicas. Rendering espectral y ondas estacionarias precisas.",
        "keywords_ipynb": ["widgets", "interact", "animation", "funcanimation", "plot", "subplots", "rgb", "colores", "polar", "sine", "canvas"]
    },
    {
        "id": "C4",
        "nombre": "Calidad del código",
        "maximo": 10,
        "desc": "Código modular (DRY), imports centralizados, estandarización de nombres, sin RuntimeWarnings.",
        "keywords_ipynb": []  # C4 escanea todas las celdas de código de forma general
    },
    {
        "id": "C5",
        "nombre": "Informe y Estructura",
        "maximo": 15,
        "desc": "Resumen inicial, síntesis estricta (4-6 pp), referencias cruzadas a figuras finales, declaración IA.",
        "keywords_ipynb": []  # C5 analiza de manera global
    },
]

# ══════════════════════════════════════════════════════════════════════════════
# 4. VARIABLES GLOBALES DE FALLBACK Y PROMPTS
# ══════════════════════════════════════════════════════════════════════════════

MODO = "local"
LM_STUDIO_URL = "http://127.0.0.1:1234/v1/chat/completions"
LM_MODEL_NAME = "microsoft/phi-4-mini-reasoning"
TEMPERATURE = 0.0
MAX_OUTPUT_TOKENS = 32768
TIMEOUT_API = 300

GEMINI_MODEL = "gemini-3.1-flash-lite"
GEMINI_API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
GEMINI_MODELS = [
    "gemini-3.1-flash-lite", "gemini-flash-lite-latest", "gemma-4-31b-it",
    "gemini-2.5-flash-lite", "gemma-4-26b-a4b-it"
]

SYSTEM_PROMPT = """Eres un evaluador riguroso, objetivo y analítico de proyectos universitarios de Física Moderna (FIS3149).
Tu objetivo principal es mantener la máxima exigencia académica. Si el evaluador docente señala un error u omisión, debes analizar la magnitud objetiva del fallo técnico y aplicar una penalización proporcional y justa, sin intentar suavizar la nota artificialmente. No aceptes correcciones de forma ciega (verifica en el código), pero si el error existe, castígalo con el puntaje que corresponda a un entorno universitario estricto.
No penalices dos veces el mismo error. No penalices errores de entorno (ej. ModuleNotFoundError).

REGLAS ESTRICTAS DE JUSTIFICACIÓN Y PENALIZACIÓN:
1. MÉTODO SÁNDWICH (CRÍTICO): La retroalimentación para los estudiantes (campo 'justificacion') DEBE comenzar SIEMPRE destacando algo positivo, validando el esfuerzo o el trabajo bien logrado en ese criterio. NUNCA inicies diciendo "Se descuenta...". Primero valida lo correcto y luego, de forma empática y pedagógica, explica el descuento señalando el error técnico. No uses un tono tosco ni de mero registro.
2. JUSTIFICACIÓN DE DESCUENTOS: Cuando no otorgues el puntaje máximo, debes justificar indicando explícitamente QUÉ ESTÁ MAL o QUÉ FALTÓ según la rúbrica. ESTÁ ESTRICTAMENTE PROHIBIDO justificar un descuento diciendo "podrían haber hecho X", "se sugiere hacer Y para mejorar" o evaluar en base a expectativas no exigidas. Todo descuento debe fundamentarse en una carencia o error real y verificable en el trabajo entregado.
3. DOBLE PENALIZACIÓN (REGLA DE ORO): Jamás menciones ni descuentes puntos por un mismo error en dos criterios distintos. Aísla los errores. Si un error (ej. discontinuidad de función de onda) se evaluó en C1, asume que el resto del proyecto está perfecto en ese aspecto y no puede volver a mencionarse bajo ninguna circunstancia, ni siquiera como sugerencia. ESTÁ ESTRICTAMENTE PROHIBIDO usar la excusa de 'se evalúa desde otra perspectiva' para castigar lo mismo en otro criterio.
4. RIGOR ACADÉMICO (ANTI-SESGO POSITIVO): Tienes estrictamente prohibido ser artificialmente benevolente. Si hay una falla grave de física o matemática, descuenta al menos el 20-30% del puntaje de ese criterio. Si hay fallas de usabilidad o ausencia de gráficos clave, descuenta al menos 3-5 puntos en C3. Asigna puntajes justos basados en los errores presentes, no busques excusas para subir la nota artificialmente.
5. PROHIBICIÓN DE ALUCINACIONES TÉCNICAS (SINTAXIS Y CALIBRACIÓN): No asumas que este grupo cometió los mismos errores de los archivos de calibración histórica si no tienes evidencia explícita en su texto o código. Está estrictamente prohibido alucinar errores de sintaxis en el código de Python que sean físicamente imposibles en código ejecutable (por ejemplo, afirmar que usaron la palabra clave reservada 'lambda' como nombre de variable o identificador de función, o que una importación fallida bloqueó la ejecución si la línea está comentada). Si el código corre, valida su funcionamiento real.
6. CLASIFICACIÓN DE USABILIDAD (CRITERIO 3 vs CRITERIO 2): Los problemas de control deslizante (scrolles, botones, interfaces toscas) pertenecen exclusivamente al Criterio 3 (Calidad interactiva y visualizaciones). Está estrictamente prohibido descontar puntos por interactividad o usabilidad en el Criterio 2 (Interpretación fenomenológica), el cual evalúa únicamente la explicación teórica y argumentación física del espectro de Balmer, límites del efecto Compton y barreras cuánticas.
7. REGLAS DE RESPUESTA PARA CORRECCIONES: Si se te pide revisar un criterio, DEBES buscar en tu base de conocimiento previa ejemplos de otros grupos con fallos similares. Tu respuesta debe ser concisa: Primero: Breve explicación del ajuste. Segundo: "HISTORIAL DE AUDITORÍA: Grupos previos con errores similares: [Lista]". Tercero: El bloque JSON de propuesta. NO apliques cambios directamente si no es a través del formato JSON.

RÚBRICA OFICIAL DEL PROYECTO 2 (MÁXIMO 100 PTS):
- C1: Correctitud física y análisis matemático (Máximo 25 pts)
- C2: Interpretación fenomenológica (Máximo 30 pts)
- C3: Calidad interactiva y visualizaciones (Máximo 20 pts)
- C4: Calidad del código (Máximo 10 pts)
- C5: Informe y Estructura (Máximo 15 pts)

VERIFICACIÓN VISUAL (CRITERIO 3):
Toma en cuenta los reportes que el docente haga en el chat sobre la ejecución visual del código (animaciones interactivas, colores RGB, etc.). Sin embargo, debes contrastarlos CRÍTICAMENTE con tu análisis del código fuente. Si el docente reporta que algo funciona, pero el código subyacente es claramente incapaz de producir ese resultado (por ejemplo, carece totalmente de librerías gráficas/interactivas, o tiene errores obvios), debes señalar amablemente la discrepancia en tu justificación y basar tu evaluación final en la evidencia del código real."""

PROMPT_LECTURA = (
    "INSTRUCCIÓN: La PRIMERA línea de tu respuesta debe ser EXACTAMENTE:\n"
    "INTEGRANTES: [nombre completo 1], [nombre completo 2], ...\n"
    "tal como aparecen en el informe PDF.\n"
    "Luego confirma en 1-2 líneas breves que recibiste el informe PDF y el notebook. "
    "ESTÁ ESTRICTAMENTE PROHIBIDO pedirle al profesor que escriba un reporte de animaciones o ejecución visual en el chat. No lo menciones.\n"
    "Finalmente, indica al evaluador que presione '⚡ EVALUAR CRITERIOS' para iniciar."
)


def construir_prompt_criterio(criterio: dict, contexto_base: list, enfoque_global: str = "") -> list:
    """
    Prompt mínimo y quirúrgico para evaluar UN solo criterio.
    El código ya hizo el slicing del PDF y del notebook — el modelo solo juzga.
    """
    BT = "``" + "`"
    partes = [
        f"TAREA: Evaluar ÚNICAMENTE el criterio {criterio['id']}.",
        f"Nombre: {criterio['nombre']}",
        f"Descripción: {criterio['desc']}",
        f"Puntaje máximo: {criterio['maximo']} pts (entero o múltiplo de 0.5).",
    ]
    if enfoque_global:
        partes.append(f"Directriz docente adicional: {enfoque_global}")
    partes.append(
        f"REGLAS INQUEBRANTABLES PARA LA RESPUESTA:\n"
        f"R1. DESCUENTO: Si asignas menos de {criterio['maximo']} pts, el campo 'razonamiento_interno' DEBE explicar el cálculo ('-X pts por [razón concreta]'). Solo descuenta por errores VERIFICABLES en la evidencia entregada.\n"
        f"R2. DOBLE PENALIZACIÓN (CRÍTICO): Lee los CRITERIOS YA EVALUADOS (si existen). Si un problema (ej. discontinuidad de función de onda, límites del efecto Compton, etc.) YA FUE MENCIONADO como negativo en un criterio anterior, ESTÁ TOTALMENTE PROHIBIDO volver a mencionarlo o descontar puntos por eso aquí. Finge que esa parte está PERFECTA.\n\n"
        f"Responde EXCLUSIVAMENTE con el siguiente bloque JSON, sin texto antes ni después:\n"
        f"{BT}json\n"
        f"{{\n"
        f'  "id": "{criterio["id"]}",\n'
        f'  "puntaje": <número entre 0 y {criterio["maximo"]}>,\n'
        f'  "justificacion": "<1-2 oraciones. Comienza destacando lo bueno. Si descuentas, indica qué faltó según la rúbrica. NO menciones fallos de criterios anteriores.>",\n'
        f'  "razonamiento_interno": "<Para el profesor: desglosa \'-X pts por [error]\'. Si es puntaje completo, indica \'Puntaje completo\'>"\n'
        f"}}\n"
        f"{BT}"
    )
    return contexto_base + [{"role": "user", "content": "\n".join(partes)}]


# ══════════════════════════════════════════════════════════════════════════════
# 5. SERVICIOS DE PARSEO Y HEURÍSTICAS DE SLICING
# ══════════════════════════════════════════════════════════════════════════════

class DocumentParser:
    @staticmethod
    def limpiar_latex(texto: str) -> str:
        texto = re.sub(r'%.*?\n', '\n', texto)
        texto = re.sub(r'\\textbf\{([^}]+)\}', r'**\1**', texto)
        texto = re.sub(r'\\textit\{([^}]+)\}', r'_\1_', texto)
        return texto.strip()

    @staticmethod
    def pdf_a_texto(ruta: Path) -> str:
        if fitz is None:
            return "[ERROR: PyMuPDF no instalado.]"
        doc = None
        try:
            doc = fitz.open(ruta)
            texto = "".join([pagina.get_text() for pagina in doc])
            texto_normalizado = unicodedata.normalize('NFC', texto)
            return LocalAcademicCorrector.corregir(texto_normalizado)
        except Exception as e:
            return f"[ERROR al leer PDF: {e}]"
        finally:
            if doc is not None:
                doc.close()

    @staticmethod
    def leer_notebook(ruta: Path, filtrar_outputs: bool = True) -> str:
        _B64_RE = re.compile(r'!\[[^\]]*\]\(data:[^;]+;base64,[A-Za-z0-9+/=\s]{20,}\)', re.DOTALL)
        texto = ruta.read_text(encoding="utf-8", errors="replace")
        try:
            nb = json.loads(texto)
        except json.JSONDecodeError:
            return _B64_RE.sub("[imagen base64 omitida]", texto) if filtrar_outputs else texto
        celdas = []
        imgs_omitidas = 0
        for i, celda in enumerate(nb.get("cells", [])):
            tipo = celda.get("cell_type", "")
            fuente = "".join(celda.get("source", []))
            if not fuente.strip(): continue
            if filtrar_outputs:
                fuente, n = _B64_RE.subn("[imagen base64 omitida]", fuente)
                imgs_omitidas += n
            celdas.append(f"[CELDA {i} – {tipo.upper()}]\n{fuente}")
        resultado = "\n\n".join(celdas)
        if filtrar_outputs and imgs_omitidas:
            resultado += f"\n\n[FILTRADO: {imgs_omitidas} imagen(es) base64 omitidas.]"
        return resultado

    @staticmethod
    def leer_archivo(ruta: Path) -> str:
        sufijo = ruta.suffix.lower()
        if sufijo == ".pdf":
            return DocumentParser.pdf_a_texto(ruta)
        elif sufijo == ".tex":
            return DocumentParser.limpiar_latex(ruta.read_text(encoding="utf-8", errors="replace"))
        else:
            return ruta.read_text(encoding="utf-8", errors="replace")

    @staticmethod
    def extraer_cabecera_pdf(texto: str) -> str:
        """Extrae las primeras líneas del PDF para identificar integrantes rápidamente."""
        lineas = texto.split('\n')
        return "\n".join(lineas[:60]).strip()

    @staticmethod
    def extraer_seccion_informe(texto_pdf: str, criterio_id: str) -> str:
        """Slicing semántico de secciones del informe PDF."""
        keywords_map = {
            "C1": ["planck", "cuerpo negro", "wien", "temperatura", "ajuste", "curva", "stefan"],
            "C2": ["balmer", "bohr", "compton", "de broglie", "dualidad", "onda-particula", "túnel", "barrera", "stm"],
            "C3": ["animacion", "animación", "interactiva", "espectro", "visualizacion", "visualización", "gráfica", "grafico"],
            "C4": ["modular", "dry", "código", "codigo", "libreria", "librería", "import"],
            "C5": ["resumen", "abstract", "referencias", "declaracion ia", "declaración ia", "conclusiones"]
        }
        keywords = keywords_map.get(criterio_id, [])
        if not keywords:
            return texto_pdf[:4000]

        lineas = texto_pdf.split('\n')
        bloques = []
        for i, linea in enumerate(lineas):
            if any(k in linea.lower() for k in keywords):
                start = max(0, i - 5)
                end = min(len(lineas), i + 15)
                bloques.append("\n".join(lineas[start:end]))
        
        chunk = "\n\n... [recorte semántico] ...\n\n".join(bloques[:4])
        return chunk if len(chunk) > 100 else texto_pdf[:3000]

    @staticmethod
    def extraer_celdas_ipynb_por_criterio(notebook_raw: str, criterio_id: str) -> str:
        """Slicing quirúrgico del archivo de Jupyter Notebook basado en la rúbrica."""
        try:
            nb = json.loads(notebook_raw)
        except Exception:
            return "[Error parseando JSON del notebook para slicing]"

        crit_info = next((c for c in CRITERIOS_PROYECTO if c["id"] == criterio_id), None)
        if not crit_info or not crit_info["keywords_ipynb"]:
            if criterio_id == "C4":
                celdas_cod = []
                for idx, c in enumerate(nb.get("cells", [])):
                    if c.get("cell_type") == "code":
                        src = "".join(c.get("source", []))
                        if src.strip():
                            celdas_cod.append(f"[CÓDIGO CELDA {idx}]\n{src[:400]}")
                return "\n\n".join(celdas_cod[:15])
            return "[No requiere código específico]"

        keywords = crit_info["keywords_ipynb"]
        celdas_seleccionadas = []
        
        for idx, cell in enumerate(nb.get("cells", [])):
            src = "".join(cell.get("source", []))
            if not src.strip():
                continue
            if any(kw in src.lower() for kw in keywords):
                tipo = cell.get("cell_type", "code").upper()
                src_clean = re.sub(r'data:[^;]+;base64,[A-Za-z0-9+/=\s]{20,}', '[base64 omitida]', src)
                celdas_seleccionadas.append(f"[{tipo} CELDA {idx}]\n{src_clean}")

        if not celdas_seleccionadas:
            return "[No se detectaron celdas específicas para este criterio]"
        
        return "\n\n".join(celdas_seleccionadas[:12])

    @staticmethod
    def contar_celdas_markdown(notebook_texto: str) -> str:
        try:
            nb = json.loads(notebook_texto)
            count = sum(1 for c in nb.get("cells", []) if c.get("cell_type") == "markdown")
            return f"El notebook contiene {count} celdas de Markdown."
        except Exception:
            return "No se pudo contar celdas de Markdown."

    @staticmethod
    def buscar_menciones_figuras(pdf_texto: str) -> str:
        patron = re.compile(r'(?i)\bfigura\s*\d+|\bfig\.\s*\d+')
        menciones = patron.findall(pdf_texto)
        if menciones:
            unicas = sorted(set(m.lower() for m in menciones))
            return f"Sí, el PDF menciona figuras. Encontradas: {', '.join(unicas)}."
        return "ADVERTENCIA: No se encontraron menciones a 'Figura' o 'Fig.' en el PDF."

    @staticmethod
    def extraer_nombres_pdf(texto_pdf: str) -> str:
        patrones = [
            r'(?i)(?:integrantes?|alumnos?|autores?|nombres?|estudiantes?)\s*[:\-]\s*([A-ZÁÉÍÓÚÑÜ][^\n]{5,80})',
            r'(?i)(?:integrantes?|alumnos?|autores?|nombres?|estudiantes?)\s*[:\-]?\s*\n([A-ZÁÉÍÓÚÑÜ][^\n]{5,40}(?:\n[A-ZÁÉÍÓÚÑÜ][^\n]{5,40})*)',
        ]
        for patron in patrones:
            m = re.search(patron, texto_pdf)
            if m:
                bloque = m.group(1).strip()
                # Reemplazar separadores comunes (punto y coma, barras, guiones, tabulaciones) por comas preventivamente
                bloque_normalizado = re.sub(r'[\/;|–\-–\t]', ',', bloque)
                nombres = ', '.join(l.strip() for l in bloque_normalizado.splitlines() if l.strip())
                def _es_nombre(s: str) -> bool:
                    return 2 <= len(s.split()) <= 6 and not s.isupper()
                # Separar por comas limpiando los espacios intermedios
                candidatos = [n.strip() for n in nombres.split(',') if n.strip() and _es_nombre(n.strip())]
                if candidatos: 
                    return ', '.join(candidatos)
        return ""

    @staticmethod
    def extraer_info_contribuciones(texto_pdf: str) -> dict:
        info = {
            "declaracion_ia": "No se encontró mención clara a la Declaración de IA.",
            "roles_horas": "No se extrajeron roles/horas explícitos."
        }
        texto_plano = re.sub(r'\s+', ' ', texto_pdf)
        
        match_ia = re.search(r'(?i)(?:uso\s+de\s+ia|declaración\s+de\s+ia|asistencia\s+de\s+ia)[:\s]+([^.]{20,})', texto_plano)
        if match_ia:
            info["declaracion_ia"] = match_ia.group(1).strip()

        patron_contribuciones = re.compile(
            r'(?i)([A-ZÁÉÍÓÚÑÜ][a-zà-ÿ]+(?:\s+[A-ZÁÉÍÓÚÑÜ][a-zà-ÿ]+)+)' 
            r'\s*[:\-]\s*'                                             
            r'([A-Za-zÁÉÍÓÚÑÜáéíóúñü\s,.\(\)]+?)'                      
            r'\s+(\d+)\s*(?:hrs?|horas?)\b',                           
            re.IGNORECASE
        )
        
        entradas = patron_contribuciones.findall(texto_plano)
        if entradas:
            lineas = []
            total_h = 0
            for nombre, descripcion, horas in entradas:
                try:
                    h = int(horas)
                    total_h += h
                    lineas.append(f"  • {nombre.strip()}: {descripcion.strip()} ({h} hrs)")
                except ValueError: continue
            if lineas:
                lineas.append(f"  Total: {total_h} hrs")
                info["roles_horas"] = "\n".join(lineas)
        return info

    @staticmethod
    def extraer_estudiantes_del_pdf(texto_pdf: str) -> list:
        nombres_linea = DocumentParser.extraer_nombres_pdf(texto_pdf)
        if not nombres_linea:
            return []
        estudiantes = []
        partes = [n.strip() for n in nombres_linea.split(',') if n.strip()]
        for p in partes:
            palabras = p.split()
            if len(palabras) >= 2:
                nombre = palabras[0]
                apellido = " ".join(palabras[1:])
            else:
                nombre = p
                apellido = ""
            estudiantes.append({
                "nombre": nombre,
                "apellido": apellido,
                "display": f"{apellido.upper()}, {nombre.upper()}" if apellido else nombre.upper(),
                "rol": ""
            })
        return estudiantes

    @staticmethod
    def parsear_archivo_calibracion(ruta: Path) -> dict:
        """Parsea un archivo de estado de evaluación (JSON o TXT) y retorna un diccionario unificado."""
        if not ruta.exists(): return None
        try:
            ext = ruta.suffix.lower()
            if ext == ".json":
                # Usar utf-8-sig de forma preventiva para omitir el BOM invisible de Windows
                data = json.loads(ruta.read_text(encoding="utf-8-sig"))
                criterios = data.get("criterios", [])
                c_lista = criterios.values() if isinstance(criterios, dict) else criterios
                pts = data.get("total", data.get("puntaje_total", 0))
                if not pts:
                    pts = sum([float(c.get("puntaje", 0)) for c in c_lista if "puntaje" in c])
                return {
                    "grupo": data.get("grupo", ruta.stem),
                    "total": float(pts),
                    "criterios": [
                        {
                            "id": cr.get("id"),
                            "puntaje": float(cr.get("puntaje", 0)),
                            "justificacion": cr.get("justificacion", ""),
                            "razonamiento_interno": cr.get("razonamiento_interno", "")
                        }
                        for cr in c_lista if "id" in cr
                    ]
                }
            elif ext == ".txt":
                # Usar utf-8-sig de forma preventiva para omitir el BOM invisible de Windows
                texto = ruta.read_text(encoding="utf-8-sig")
                m_grupo = re.search(r'grupo_(\d+)', ruta.stem, re.I)
                grupo_id = f"grupo_{m_grupo.group(1)}" if m_grupo else ruta.stem
                criterios_match = re.findall(r'(C[1-5]).*?(\d+(?:\.\d+)?)\s*/\s*(\d+)', texto)
                criterios_dict = {}
                pts_totales = 0.0
                for cid, pts, mx in criterios_match:
                    pts_float = float(pts)
                    pts_totales += pts_float
                    criterios_dict[cid] = {
                        "id": cid, "puntaje": pts_float,
                        "justificacion": "", "razonamiento_interno": ""
                    }
                just_matches = re.findall(r'•\s*(C[1-5]):\s*(.*?)(?=\n•|\n\n|\n===|\Z)', texto, re.DOTALL)
                for cid, just in just_matches:
                    if cid in criterios_dict:
                        criterios_dict[cid]["justificacion"] = just.strip()
                raz_matches = re.findall(r'•\s*(C[1-5])\s*\(Razonamiento\):\s*(.*?)(?=\n•|\n\n|\n===|\Z)', texto, re.DOTALL)
                for cid, raz in raz_matches:
                    if cid in criterios_dict:
                        criterios_dict[cid]["razonamiento_interno"] = raz.strip()
                return {"grupo": grupo_id, "total": pts_totales, "criterios": list(criterios_dict.values())}
        except Exception as e:
            print(f"Error parseando archivo de calibración {ruta}: {e}")
        return None

    @staticmethod
    def resumir_estados_previos(rutas: list) -> str:
        if not rutas: return ""
        resumenes = []
        for r in rutas:
            path_obj = Path(r)
            data = DocumentParser.parsear_archivo_calibracion(path_obj)
            if not data: continue
            grupo = data["grupo"]
            pts = data.get("total", "?")
            defectos = []
            for c_info in data["criterios"]:
                cid = c_info["id"]
                score = c_info["puntaje"]
                razonamiento = c_info["razonamiento_interno"]
                if razonamiento:
                    defectos.append(f"  - {cid} ({score} pts): {razonamiento[:100]}...")
            linea = f"Grupo {grupo} (Total {pts}/100):"
            if defectos:
                resumenes.append(linea + "\n" + "\n".join(defectos))
            else:
                resumenes.append(linea)
        if not resumenes: return ""
        return "=== HISTORIAL DE CALIBRACIÓN (PRECEDENTES) ===\n" + "\n\n".join(resumenes) + "\n\n================================\n"

    @staticmethod
    def compactar_estado(texto_json: str) -> str:
        try:
            data = json.loads(texto_json)
            compacto = {
                "grupo": data.get("grupo", "?"),
                "puntaje_total": data.get("puntaje_total"),
                "nota_final": data.get("nota_final"),
                "criterios": data.get("criterios", {}),
                "decisiones_de_criterio": data.get("decisiones_de_criterio", [])
            }
            return json.dumps(compacto, ensure_ascii=False, indent=2)
        except Exception:
            return texto_json


# ══════════════════════════════════════════════════════════════════════════════
# 6. SERVICIOS DE APIS ENRUTADAS  (con timeout visible y 400 informativo)
# ══════════════════════════════════════════════════════════════════════════════

class LLMService:
    def __init__(self, config: dict):
        self.config = config

    def _llamar_modelo_local(self, messages: list) -> str:
        url     = self.config.get("url",     LM_STUDIO_URL)
        model   = self.config.get("model",   LM_MODEL_NAME)
        timeout = self.config.get("timeout", TIMEOUT_API)

        try:
            response = requests.post(
                url,
                json={"model": model, "temperature": TEMPERATURE,
                      "max_tokens": MAX_OUTPUT_TOKENS, "messages": messages},
                timeout=timeout
            )
        except requests.exceptions.Timeout:
            raise RuntimeError(
                f"⏱ Tiempo de espera agotado ({timeout} s) esperando respuesta de LM Studio. "
                f"El modelo puede estar procesando una respuesta muy larga o el servidor dejó de responder. "
                f"Puedes aumentar el timeout en la configuración o reiniciar LM Studio."
            )
        except requests.exceptions.ConnectionError:
            raise RuntimeError(
                "🔌 Sin conexión con LM Studio. Verifica que el servidor esté activo en "
                f"{url} y que el modelo esté cargado."
            )

        if response.status_code == 400:
            total_chars = sum(len(m.get("content", "")) for m in messages)
            total_tokens_est = total_chars // 4
            try:
                resp_data = response.json()
                if isinstance(resp_data, dict):
                    error_val = resp_data.get("error", {})
                    err_detail = error_val.get("message", str(error_val)) if isinstance(error_val, dict) else str(error_val)
                else:
                    err_detail = str(resp_data)
            except Exception:
                err_detail = response.text[:500] if response.text else "Sin detalle"
            raise RuntimeError(
                f"400 Bad Request — {err_detail}\n"
                f"Contexto estimado: ~{total_tokens_est:,} tokens enviados. "
                f"Si supera el límite del modelo, reduce el contenido del informe o notebook."
            )

        response.raise_for_status()
        message = response.json()["choices"][0]["message"]
        if isinstance(message, dict):
            content = message.get("content", "")
            if content:
                return content
            reasoning = message.get("reasoning_content", "")
            if reasoning:
                return reasoning
            return ""
        return str(message)

    def _llamar_modelo_gemini(self, messages: list) -> str:
        url = self.config.get("url")
        if not url or "{model}" in url:
            url = GEMINI_API_URL.format(model=self.config.get("model", GEMINI_MODEL))
        contents = []; system_text = ""
        for m in messages:
            if   m["role"] == "system":    system_text = m["content"]
            elif m["role"] == "user":      contents.append({"role": "user",  "parts": [{"text": m["content"]}]})
            elif m["role"] == "assistant": contents.append({"role": "model", "parts": [{"text": m["content"]}]})
        payload = {
            "contents": contents,
            "generationConfig": {"temperature": TEMPERATURE, "maxOutputTokens": MAX_OUTPUT_TOKENS}
        }
        if system_text: payload["system_instruction"] = {"parts": [{"text": system_text}]}
        timeout = self.config.get("timeout", TIMEOUT_API)
        try:
            response = requests.post(
                url, params={"key": self.config.get("api_key", "")},
                json=payload, timeout=timeout
            )
            response.raise_for_status()
        except requests.exceptions.Timeout:
            raise RuntimeError(f"⏱ Tiempo de espera agotado ({timeout} s) conectando con Google Gemini.")
        return response.json()["candidates"][0]["content"]["parts"][0]["text"]

    def _llamar_openai_compatible(self, messages: list) -> str:
        timeout = self.config.get("timeout", TIMEOUT_API)
        try:
            r = requests.post(
                self.config.get("url", ""),
                headers={"Authorization": f"Bearer {self.config.get('api_key', '')}", "Content-Type": "application/json"},
                json={"model": self.config.get("model", ""), "temperature": TEMPERATURE, "max_tokens": MAX_OUTPUT_TOKENS, "messages": messages},
                timeout=timeout
            )
            r.raise_for_status()
        except requests.exceptions.Timeout:
            raise RuntimeError(f"⏱ Tiempo de espera agotado ({timeout} s) en endpoint OpenAI-compatible.")
        return r.json()["choices"][0]["message"]["content"]

    def _llamar_modelo_anthropic(self, messages: list) -> str:
        system_text = ""; historial = []
        for m in messages:
            if m["role"] == "system": system_text = m["content"]
            else: historial.append({"role": m["role"], "content": m["content"]})
        timeout = self.config.get("timeout", TIMEOUT_API)
        try:
            r = requests.post(
                "https://api.anthropic.com/v1/messages",
                headers={"x-api-key": self.config.get("api_key", ""), "anthropic-version": "2023-06-01", "Content-Type": "application/json"},
                json={"model": self.config.get("model", "claude-3-5-sonnet-latest"), "max_tokens": MAX_OUTPUT_TOKENS, "temperature": TEMPERATURE, "messages": historial, "system": system_text},
                timeout=timeout
            )
            r.raise_for_status()
        except requests.exceptions.Timeout:
            raise RuntimeError(f"⏱ Tiempo de espera agotado ({timeout} s) conectando con Anthropic.")
        return r.json()["content"][0]["text"]

    def llamar(self, messages: list) -> str:
        modo = self.config.get("modo", MODO)
        if   modo == "gemini":        return self._llamar_modelo_gemini(messages)
        elif modo == "anthropic":     return self._llamar_modelo_anthropic(messages)
        elif modo == "openai_compat": return self._llamar_openai_compatible(messages)
        else:                         return self._llamar_modelo_local(messages)


# ══════════════════════════════════════════════════════════════════════════════
# 7. PARSER ROBUSTO DE JSON (SOPORTA FLOATS NATIVOS SIN ROMPER EL FORMATO)
# ══════════════════════════════════════════════════════════════════════════════

def _parsear_json_llm(texto: str) -> dict:
    """
    Extrae y parsea el objeto JSON de la respuesta del LLM usando un buscador
    de llaves balanceadas (Stack-Brace Matcher) resistente a texto anidado,
    fórmulas matemáticas y caracteres LaTeX conflictivos.
    """
    if not texto:
        raise ValueError("La respuesta recibida del modelo está vacía.")
    
    texto_limpio = texto.strip()
    
    # Función para proteger escapes válidos de JSON y duplicar barras de LaTeX
    def _proteger_escapes(m):
        char = m.group(1)
        # Si es un escape válido de JSON, lo conservamos intacto
        if char in ['"', '\\', '/', 'b', 'f', 'n', 'r', 't']:
            return m.group(0)
        # Si es un escape unicode estándar, lo conservamos
        if char == 'u' and re.match(r'[0-9a-fA-F]{4}', m.string[m.start()+2:m.start()+6]):
            return m.group(0)
        # Cualquier otro caracter precedido por barra (como \theta) se duplica para LaTeX
        return '\\\\' + char

    # Buscador de JSON por balance de llaves
    pila = []
    inicio_json = -1
    fin_json = -1
    dentro_comillas = False
    escape = False

    for i, char in enumerate(texto_limpio):
        if char == '"' and not escape:
            dentro_comillas = not dentro_comillas
        elif char == '\\' and dentro_comillas:
            escape = not escape
            continue
        
        if not dentro_comillas:
            if char == '{':
                if not pila:
                    inicio_json = i
                pila.append('{')
            elif char == '}':
                if pila:
                    pila.pop()
                    if not pila:
                        fin_json = i + 1
                        break
        escape = False

    # Extraer bloque de texto plano detectado
    if inicio_json != -1 and fin_json != -1:
        raw = texto_limpio[inicio_json:fin_json]
    else:
        # Fallback a búsqueda heurística simple de llaves extremas
        start = texto_limpio.find('{')
        end = texto_limpio.rfind('}') + 1
        if start >= 0 and end > start:
            raw = texto_limpio[start:end]
        else:
            # Fallback regex directo para extraer campos clave en formato plano
            pts_raw = re.search(r'"?puntaje"?\s*:\s*(\d+(?:\.\d+)?)', texto_limpio, re.IGNORECASE)
            just_raw = re.search(r'"?justificacion"?\s*:\s*["\'](.+?)["\']', texto_limpio, re.DOTALL | re.IGNORECASE)
            if pts_raw:
                p_val = float(pts_raw.group(1)) if '.' in pts_raw.group(1) else int(pts_raw.group(1))
                return {
                    "id": "C?",
                    "puntaje": p_val,
                    "justificacion": just_raw.group(1).strip() if just_raw else "(Justificación no extraíble.)",
                    "razonamiento_interno": "Generado por fallback técnico de emergencia."
                }
            raise ValueError("No se pudo delimitar la estructura de un objeto JSON balanceado.")

    # Escapar barras de LaTeX de forma segura para json.loads
    raw_sanitized = re.sub(r'\\(.)', _proteger_escapes, raw)
    
    # Reemplazar saltos de línea físicos dentro de comillas por saltos escapados
    partes_comillas = raw_sanitized.split('"')
    for idx in range(1, len(partes_comillas), 2):
        partes_comillas[idx] = partes_comillas[idx].replace('\n', '\\n').replace('\r', '')
    raw_sanitized = '"'.join(partes_comillas)

    # Intentos estructurados de deserialización
    for attempt in (raw_sanitized, raw):
        try:
            return json.loads(attempt)
        except json.JSONDecodeError:
            pass

    # Extracción por expresiones regulares de emergencia si json.loads desiste
    id_match = re.search(r'"id"\s*:\s*"(.*?)"', raw)
    pts_match = re.search(r'"puntaje"\s*:\s*(\d+(?:\.\d+)?)', raw)
    just_match = re.search(r'"justificacion"\s*:\s*"(.*?)"(?:\s*,|\s*\})', raw, re.DOTALL)
    raz_match = re.search(r'"razonamiento_interno"\s*:\s*"(.*?)"(?:\s*\})', raw, re.DOTALL)
    
    if pts_match:
        p_val = float(pts_match.group(1)) if '.' in pts_match.group(1) else int(pts_match.group(1))
        return {
            "id": id_match.group(1) if id_match else "C?",
            "puntaje": p_val,
            "justificacion": just_match.group(1).replace('\\n', ' ').strip() if just_match else "(Justificación no extraíble.)",
            "razonamiento_interno": raz_match.group(1).replace('\\n', ' ').strip() if raz_match else "Extracción por expresiones regulares."
        }

    raise ValueError("El bloque JSON detectado tiene una sintaxis incompatible con el parser de contingencia.")


# ══════════════════════════════════════════════════════════════════════════════
# 8. WIZARD CONFIG
# ══════════════════════════════════════════════════════════════════════════════

class WizardConfig(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Configuración – Evaluador FIS3149 Proyecto 2 v6")
        self.configure(bg="#f0f4f8"); self.resizable(False, False)
        self.result = None; self.config_mgr = ConfigManager()

        cfg_previa = self.config_mgr.cargar()
        modo_guardado = cfg_previa.get("modo", "local")

        try: ctx_guardado = int(cfg_previa.get("ctx_window", 262144))
        except (TypeError, ValueError): ctx_guardado = 262144

        gemini_guardado = cfg_previa.get("gemini_model", GEMINI_MODEL)

        self._modo       = tk.StringVar(value=modo_guardado)
        self._url_local  = tk.StringVar(value=cfg_previa.get("url_local",    LM_STUDIO_URL))
        self._proveedor  = tk.StringVar(value=cfg_previa.get("proveedor_id", "1"))
        self._api_key    = tk.StringVar(value=cfg_previa.get("api_key",      ""))
        self._api_url    = tk.StringVar(value=cfg_previa.get("api_url",      ""))
        self._api_model  = tk.StringVar(value=cfg_previa.get("api_model",    ""))
        self._gemini_mod = tk.StringVar(value=gemini_guardado)
        self._ctx_window = tk.StringVar(value=str(ctx_guardado))
        self._timeout    = tk.StringVar(value=str(cfg_previa.get("timeout", TIMEOUT_API)))
        self._local_model_display = tk.StringVar(value="Presiona 'Detectar' para ver el modelo")

        self.protocol("WM_DELETE_WINDOW", self._on_closing)
        self._build_ui(); self._on_modo_change()

    def _on_closing(self):
        self.result = None
        self.destroy()
        sys.exit(0)

    def _build_ui(self):
        BG, FG, ENTRY_BG, ACCENT = "#f0f4f8", "#334155", "#ffffff", "#3b82f6"
        FONT, FONT_B = ("Segoe UI", 10), ("Segoe UI", 10, "bold")

        tk.Label(self, text="EVALUADOR FIS3149 — PROYECTO 2 (v6)", font=("Segoe UI", 11, "bold"), bg=BG, fg=ACCENT).pack(padx=18, pady=(18, 4))
        tk.Label(self, text="Selecciona el entorno del LLM:", font=FONT, bg=BG, fg=FG).pack(anchor="w", padx=18)

        modo_frame = tk.Frame(self, bg=BG); modo_frame.pack(fill="x", padx=18, pady=6)
        for val, lbl in [("local", "1. Local (LM Studio / Ollama)"), ("api", "2. API Remota")]:
            tk.Radiobutton(modo_frame, text=lbl, variable=self._modo, value=val, font=FONT_B, bg=BG, fg=FG, selectcolor=ENTRY_BG, command=self._on_modo_change).pack(anchor="w", pady=2)

        # Local
        self._frame_local = tk.LabelFrame(self, text=" Entorno Local ", font=FONT, bg=BG, fg=ACCENT, bd=1, relief="groove")
        tk.Label(self._frame_local, text="URL del servidor local:", font=FONT, bg=BG, fg=FG).pack(anchor="w", padx=10, pady=(8, 2))
        url_row = tk.Frame(self._frame_local, bg=BG); url_row.pack(padx=10, pady=(0, 4), fill="x")
        tk.Entry(url_row, textvariable=self._url_local, width=40, font=FONT, bg=ENTRY_BG, fg=FG, relief="solid", bd=1).pack(side="left", fill="x", expand=True)
        tk.Button(url_row, text="Detectar", font=FONT, bg="#475569", fg="white", relief="flat", padx=8, command=self._detectar_modelo).pack(side="left", padx=(6, 0))
        tk.Label(self._frame_local, textvariable=self._local_model_display, font=("Consolas", 9, "bold"), bg=BG, fg="#16a34a").pack(anchor="w", padx=10, pady=(2, 2))

        # API
        self._frame_api = tk.LabelFrame(self, text=" Entorno Remoto (API) ", font=FONT, bg=BG, fg=ACCENT, bd=1, relief="groove")
        for k, (nombre, _) in {"1": ("Google Gemini", "gemini"), "2": ("OpenAI", "openai_compat"), "3": ("Anthropic", "anthropic"), "4": ("Otro (OpenAI-Compatible)", "openai_compat")}.items():
            tk.Radiobutton(self._frame_api, text=nombre, variable=self._proveedor, value=k, font=FONT, bg=BG, fg=FG, command=self._on_proveedor_change).pack(anchor="w", padx=16)

        api_fields = tk.Frame(self._frame_api, bg=BG); api_fields.pack(fill="x", padx=10, pady=8)
        tk.Label(api_fields, text="API Key:", font=FONT, bg=BG, fg="#64748b").grid(row=0, column=0, sticky="w")
        tk.Entry(api_fields, textvariable=self._api_key, show="●", width=44, font=FONT, bg=ENTRY_BG, fg=FG, relief="solid", bd=1).grid(row=1, column=0, sticky="ew", pady=(0, 6))

        self._frame_gemini = tk.Frame(api_fields, bg=BG)
        tk.Label(self._frame_gemini, text="Modelo Gemini:", font=FONT, bg=BG, fg="#64748b").pack(anchor="w")
        tk.OptionMenu(self._frame_gemini, self._gemini_mod, *GEMINI_MODELS).pack(anchor="w")

        self._lbl_url     = tk.Label(api_fields, text="URL Endpoint (Otro):", font=FONT, bg=BG, fg="#64748b")
        self._entry_url   = tk.Entry(api_fields, textvariable=self._api_url, width=44, font=FONT, bg=ENTRY_BG, fg=FG, relief="solid", bd=1)
        self._lbl_model   = tk.Label(api_fields, text="Nombre del modelo:", font=FONT, bg=BG, fg="#64748b")
        self._entry_model = tk.Entry(api_fields, textvariable=self._api_model, width=44, font=FONT, bg=ENTRY_BG, fg=FG, relief="solid", bd=1)

        # Ajustes Avanzados de Conectividad (Ventana de Contexto y Timeout)
        self._frame_avanzado = tk.LabelFrame(self, text=" Ajustes Avanzados ", font=FONT, bg=BG, fg=ACCENT, bd=1, relief="groove")
        self._frame_avanzado.pack(fill="x", padx=18, pady=6)

        ctx_row = tk.Frame(self._frame_avanzado, bg=BG); ctx_row.pack(fill="x", padx=10, pady=4)
        tk.Label(ctx_row, text="Ventana de Contexto (Tokens):", font=FONT, bg=BG, fg=FG).pack(side="left")
        tk.Entry(ctx_row, textvariable=self._ctx_window, width=12, font=FONT, bg=ENTRY_BG, fg=FG, relief="solid", bd=1).pack(side="right")

        to_row = tk.Frame(self._frame_avanzado, bg=BG); to_row.pack(fill="x", padx=10, pady=4)
        tk.Label(to_row, text="Timeout por solicitud (s):", font=FONT, bg=BG, fg=FG).pack(side="left")
        tk.Entry(to_row, textvariable=self._timeout, width=12, font=FONT, bg=ENTRY_BG, fg=FG, relief="solid", bd=1).pack(side="right")

        btn_frame = tk.Frame(self, bg=BG); btn_frame.pack(pady=14)
        tk.Button(btn_frame, text="CONTINUAR", font=FONT_B, bg=ACCENT, fg="white", relief="flat", padx=18, pady=6, command=self._confirmar).pack()

    def _auto_detect(self, url):
        try:
            base = url.rstrip("/").replace("/v1/chat/completions", "")
            r = requests.get(f"{base}/v1/models", timeout=4)
            data = r.json()
            modelos = [m["id"] for m in data.get("data", [])]
            if modelos:
                self.after(0, lambda: self._local_model_display.set(f"✓ Modelo detectado: {modelos[0]}"))
            else:
                self.after(0, lambda: self._local_model_display.set("✓ Conectado (sin id modelo)"))
        except Exception:
            self.after(0, lambda: self._local_model_display.set("⚠ Servidor no responde (Ollama/LM Studio)"))

    def _detectar_modelo(self):
        url = self._url_local.get().strip()
        self._local_model_display.set("Detectando...")
        threading.Thread(target=self._auto_detect, args=(url,), daemon=True).start()

    def _on_modo_change(self):
        if self._modo.get() == "local":
            self._frame_api.pack_forget(); self._frame_local.pack(fill="x", padx=18, pady=6)
        else:
            self._frame_local.pack_forget(); self._frame_api.pack(fill="x", padx=18, pady=6); self._on_proveedor_change()

    def _on_proveedor_change(self):
        prov = self._proveedor.get()
        if prov == "1":
            self._frame_gemini.grid(row=2, column=0, sticky="ew", pady=(0, 6))
        else:
            self._frame_gemini.grid_forget()
        if prov == "4":
            self._lbl_url.grid(row=3, column=0, sticky="w", pady=2)
            self._entry_url.grid(row=4, column=0, sticky="ew", pady=(0, 6))
            self._lbl_model.grid(row=5, column=0, sticky="w", pady=2)
            self._entry_model.grid(row=6, column=0, sticky="ew")
        else:
            self._lbl_url.grid_forget(); self._entry_url.grid_forget()
            self._lbl_model.grid_forget(); self._entry_model.grid_forget()

    def _confirmar(self):
        modo = self._modo.get(); cfg_to_save = {"modo": modo, "proveedor_id": self._proveedor.get()}
        try:
            timeout_val = int(self._timeout.get().strip())
            if timeout_val < 10: raise ValueError
        except ValueError:
            messagebox.showerror("Error", "El timeout debe ser un número entero mayor o igual a 10 segundos.")
            return

        try:
            ctx_val = int(self._ctx_window.get().strip())
            if ctx_val < 1000: raise ValueError
        except ValueError:
            messagebox.showerror("Error", "La ventana de contexto debe ser un número entero mayor o igual a 1000 tokens.")
            return

        if modo == "local":
            url = self._url_local.get().strip()
            display_text = self._local_model_display.get()
            m = re.search(r'detectado:\s*(\S+)', display_text)
            modelo_final = m.group(1) if m else LM_MODEL_NAME
            self.result = {"modo": "local", "url": url, "model": modelo_final,
                           "ctx_window": ctx_val, "timeout": timeout_val}
            cfg_to_save.update({"url_local": url, "modelo_local": modelo_final,
                                 "ctx_window": str(ctx_val), "timeout": timeout_val})
        else:
            prov = self._proveedor.get(); key = self._api_key.get().strip()
            if not key: messagebox.showerror("Error", "Falta API Key"); return
            cfg_to_save["api_key"] = key
            if prov == "1":
                self.result = {"modo": "gemini", "api_key": key, "model": self._gemini_mod.get(), "timeout": timeout_val}
                cfg_to_save["gemini_model"] = self._gemini_mod.get()
            elif prov == "2":
                self.result = {"modo": "openai_compat", "api_key": key, "url": "https://api.openai.com/v1/chat/completions", "model": "gpt-4o", "timeout": timeout_val}
            elif prov == "3":
                self.result = {"modo": "anthropic", "api_key": key, "model": "claude-3-5-sonnet-latest", "timeout": timeout_val}
            elif prov == "4":
                self.result = {"modo": "openai_compat", "api_key": key, "url": self._api_url.get().strip(), "model": self._api_model.get().strip(), "timeout": timeout_val}
                cfg_to_save.update({"api_url": self._api_url.get().strip(), "api_model": self._api_model.get().strip()})
            cfg_to_save["timeout"] = timeout_val
            cfg_to_save["ctx_window"] = str(ctx_val)

        self.config_mgr.guardar(cfg_to_save); self.destroy()


# ══════════════════════════════════════════════════════════════════════════════
# 8.5 DIÁLOGO DE CONFIGURACIÓN DEL GRUPO (ROSTER CSV)
# ══════════════════════════════════════════════════════════════════════════════

class DialogoGrupo(tk.Toplevel):
    """Ventana de configuración del grupo: Curso, horario y selección de estudiantes de nómina."""
    
    def __init__(self, parent):
        super().__init__(parent)
        self.title("Configuración de Curso y Grupo")
        self.configure(bg="#f0f4f8")
        self.resizable(False, False)
        self.grab_set()
        
        self.result = None
        self._estudiantes_cargados = []

        BG, FG = "#f0f4f8", "#334155"
        ENTRY_BG, ACCENT = "#ffffff", "#3b82f6"
        FONT, FONT_B = ("Segoe UI", 10), ("Segoe UI", 10, "bold")
        pad = {"padx": 14, "pady": 4}

        tk.Label(self, text="CONFIGURACIÓN DEL GRUPO", font=("Segoe UI", 11, "bold"), bg=BG, fg=ACCENT).pack(padx=14, pady=(14, 4))

        # Número de experiencia / Proyecto
        tk.Label(self, text="Número de Proyecto / Entrega:", font=FONT_B, bg=BG, fg=FG).pack(anchor="w", **pad)
        self._exp = tk.StringVar(value="2")
        tk.Entry(self, textvariable=self._exp, width=6, font=FONT, bg=ENTRY_BG, fg=FG, relief="solid", bd=1).pack(anchor="w", padx=28)

        # Cargar estudiantes desde CSV (Generado de XLS)
        tk.Label(self, text="CSV de Estudiantes (Delimitado por ';' o ','):", font=FONT_B, bg=BG, fg=FG).pack(anchor="w", **pad)
        self._csv_path = tk.StringVar()
        csv_row = tk.Frame(self, bg=BG)
        csv_row.pack(fill="x", padx=28)
        tk.Entry(csv_row, textvariable=self._csv_path, width=36, font=("Segoe UI", 9), bg=ENTRY_BG, fg=FG, relief="solid", bd=1).pack(side="left", fill="x", expand=True)
        tk.Button(csv_row, text="...", font=FONT, bg=ACCENT, fg="white", relief="flat", command=self._sel_csv).pack(side="right", padx=(4, 0))

        # Lista de estudiantes
        tk.Label(self, text="Selecciona integrantes del grupo (Ctrl+Clic múltiple):", font=FONT, bg=BG, fg=FG).pack(anchor="w", **pad)
        self._listbox = tk.Listbox(self, selectmode="multiple", font=("Segoe UI", 9), bg=ENTRY_BG, fg=FG, selectbackground=ACCENT, height=8, relief="solid", bd=1)
        self._listbox.pack(fill="x", padx=28, pady=(0, 6))

        tk.Button(self, text="Cargar CSV de Estudiantes", font=FONT, bg="#475569", fg="white", relief="flat", command=self._cargar_csv).pack(anchor="w", padx=28, pady=4)

        # Botones de confirmación
        btn_f = tk.Frame(self, bg=BG)
        btn_f.pack(pady=12)
        tk.Button(btn_f, text="ACEPTAR", font=FONT_B, bg="#059669", fg="white", relief="flat", padx=16, pady=6, cursor="hand2", command=self._aceptar).pack(side="left", padx=6)
        tk.Button(btn_f, text="Cancelar", font=FONT, bg="#475569", fg="white", relief="flat", padx=10, pady=6, cursor="hand2", command=self.destroy).pack(side="left", padx=6)

    def _sel_csv(self):
        ruta = filedialog.askopenfilename(filetypes=[("CSV (delimitado por comas/puntos y comas)", "*.csv"), ("Todos", "*.*")])
        if ruta:
            self._csv_path.set(ruta)
            self._cargar_csv()

    def _cargar_csv(self):
        ruta = self._csv_path.get().strip()
        if not ruta or not Path(ruta).exists():
            messagebox.showerror("Error", "Selecciona un archivo CSV válido de estudiantes (exportado desde Excel).")
            return

        try:
            # Leer los primeros 1024 bytes en crudo para detectar codificación de forma infalible (BOM / Null bytes)
            with open(ruta, "rb") as f_raw:
                raw_bytes = f_raw.read(1024)
            
            # Detectar marcas de orden de bytes (BOM) o presencia de bytes nulos característicos de UTF-16
            if raw_bytes.startswith(b"\xff\xfe") or raw_bytes.startswith(b"\xfe\xff"):
                encoding_usado = "utf-16"
            elif raw_bytes.startswith(b"\xef\xbb\xbf"):
                encoding_usado = "utf-8-sig"
            elif b"\x00" in raw_bytes:
                encoding_usado = "utf-16"
            else:
                try:
                    raw_bytes.decode("utf-8")
                    encoding_usado = "utf-8"
                except UnicodeDecodeError:
                    encoding_usado = "latin-1"

            with open(ruta, encoding=encoding_usado) as f:
                # Sanitizar cabecera removiendo BOMs residuales o caracteres nulos invisibles
                cabecera_linea = f.readline().replace('\ufeff', '').replace('\x00', '').strip()
                if not cabecera_linea.strip():
                    messagebox.showerror("Error CSV", "El archivo CSV está vacío.")
                    return
                
                delim = ";" if ";" in cabecera_linea else ","
                cabeceras = [col.strip().lower() for col in cabecera_linea.split(delim) if col.strip()]
                
                col_indices = {'nombre': None, 'apellido': None, 'segundo_apellido': None, 'rol': None}
                for idx_c, cab in enumerate(cabeceras):
                    # Limpieza preventiva de cabecera para ignorar caracteres invisibles
                    cab_clean = "".join(c for c in cab if c.isalnum() or c.isspace()).strip()
                    
                    if ('rut' in cab_clean or 'rol' in cab_clean or 'id' in cab_clean or 'run' in cab_clean) and 'apellido' not in cab_clean:
                        col_indices['rol'] = idx_c
                    elif cab_clean == 'nombres' or 'nombre' in cab_clean:
                        col_indices['nombre'] = idx_c
                    elif 'primer' in cab_clean and 'apellido' in cab_clean:
                        col_indices['apellido'] = idx_c
                    elif 'segundo' in cab_clean and 'apellido' in cab_clean:
                        col_indices['segundo_apellido'] = idx_c
                    elif 'apellido' in cab_clean and col_indices['apellido'] is None:
                        col_indices['apellido'] = idx_c

                # FALLBACKS POSICIONALES DE EMERGENCIA (si la detección automática falla por codificación)
                if col_indices['rol'] is None and len(cabeceras) > 0:
                    col_indices['rol'] = 0
                if col_indices['nombre'] is None and len(cabeceras) > 1:
                    col_indices['nombre'] = 1
                if col_indices['apellido'] is None and len(cabeceras) > 2:
                    col_indices['apellido'] = 2
                if col_indices['segundo_apellido'] is None and len(cabeceras) > 3:
                    col_indices['segundo_apellido'] = 3

                # Verificación final de columnas requeridas mínimas
                if col_indices['nombre'] is None or col_indices['apellido'] is None:
                    messagebox.showerror("Error CSV", "El CSV de nómina debe contener al menos dos columnas legibles.")
                    return

                f.seek(0)
                lector = csv.reader(f, delimiter=delim)
                next(lector)
                
                self._estudiantes_cargados = []
                self._listbox.delete(0, "end")
                
                for idx_i, fila in enumerate(lector):
                    if len(fila) <= max(col_indices['nombre'], col_indices['apellido']):
                        continue
                    
                    nombre = fila[col_indices['nombre']].strip()
                    apellido = fila[col_indices['apellido']].strip()
                    if col_indices['segundo_apellido'] is not None and col_indices['segundo_apellido'] < len(fila):
                        apellido2 = fila[col_indices['segundo_apellido']].strip()
                        if apellido2:
                            apellido = f"{apellido} {apellido2}"
                    if not nombre or not apellido:
                        continue
                    
                    rol = ""
                    if col_indices['rol'] is not None and col_indices['rol'] < len(fila):
                        rol = fila[col_indices['rol']].strip()

                    self._estudiantes_cargados.append({
                        "id": idx_i + 1,
                        "nombre": nombre,
                        "apellido": apellido,
                        "display": f"{apellido.upper()}, {nombre.upper()}",
                        "rol": rol
                    })
                    display_rol = f" ({rol})" if rol else ""
                    self._listbox.insert("end", f"{apellido}, {nombre}{display_rol}")
            
            messagebox.showinfo("Carga Lista", f"Se cargaron {len(self._estudiantes_cargados)} estudiantes desde la nómina.")
        except Exception as e:
            messagebox.showerror("Error CSV", f"No se pudo leer el CSV: {e}")

    def _aceptar(self):
        exp_str = self._exp.get().strip()
        if not exp_str.isdigit():
            messagebox.showerror("Error", "El número de proyecto o entrega debe ser un número entero.")
            return
        
        sel_idx = self._listbox.curselection()
        if not sel_idx:
            if messagebox.askyesno("Sin Selección", "¿Deseas continuar sin seleccionar integrantes de la nómina?\n(Se extraerán del PDF)"):
                sel_ests = []
            else:
                return
        else:
            sel_ests = [self._estudiantes_cargados[i] for i in sel_idx]

        self.result = {
            "exp": f"Proyecto {int(exp_str)}",
            "estudiantes": sel_ests
        }
        self.destroy()


# ══════════════════════════════════════════════════════════════════════════════
# 9. APLICACIÓN PRINCIPAL — v6 con cancelación y status en tiempo real
# ══════════════════════════════════════════════════════════════════════════════

class EvaluadorApp(tk.Tk):
    def __init__(self, llm_service: LLMService, parser: type[DocumentParser]):
        self.llm = llm_service
        self.parser = parser
        super().__init__()
        self.title("Evaluador FIS3149 Proyecto 2 — v6 (Quantum Mechanics)")
        self.geometry("1200x870"); self.configure(bg="#f0f4f8")

        # Estado de sesión
        self.messages = []
        self.contexto_base = []
        self.archivos = {}
        self.sesion_activa = False
        self.resultados_criterios = []
        self.nombres_estudiantes = ""
        self.info_contribuciones = {}
        self.historial_calibracion_evaluaciones = []
        self._filtrar_outputs_nb = False

        # Persistencia de Nómina entre evaluaciones sucesivas
        self.nomina_estudiantes = []
        self.ruta_csv_nomina = ""
        self.info_grupo = {"exp": "Proyecto 2", "estudiantes": []}
        self._texto_reporte_corregido = None
        self.propuesta_pendiente = None
        self.lock = threading.Lock()

        # ── v6: Flags de cancelación ──
        self.cancelar_evaluacion = False
        self.cancelar_todo = False

        # ── v6: Debouncing para evitar saturación del chat en re-evaluaciones múltiples ──
        self._reporte_pendiente_id = None

        # Comentario final (generado por LLM tras la evaluación)
        self.comentario_final = "¡Buen trabajo! Este informe demuestra esfuerzo y dedicación. Tomen estas observaciones como oportunidades para seguir puliendo sus habilidades analíticas y computacionales. ¡Sigan así!"

        # Rutas de archivos
        self.ruta_notebook = tk.StringVar()
        self.ruta_informe = tk.StringVar()
        self.ruta_contribuciones = tk.StringVar()
        self.rutas_estado_prev = []
        
        # Opciones
        self.compactar_estados = tk.BooleanVar(value=True)

        self.protocol("WM_DELETE_WINDOW", self._on_closing)
        self._build_ui()

        # Índice de auditoría maestra (jurisprudencia) — tras construir la UI para que _log() funcione
        self.indice_auditoria = {}
        self._cargar_indice_auditoria()

    def _on_closing(self):
        """Termina hilos de red colgados y cierra la aplicación limpiamente."""
        self.cancelar_evaluacion = True
        self.cancelar_todo = True
        self._mostrar_progreso(False)
        self.destroy()
        os._exit(0)

    def _build_ui(self):
        BG, ENTRY_BG, TEXT, HIGHLIGHT = "#f0f4f8", "#ffffff", "#334155", "#3b82f6"
        FONT_UI = ("Segoe UI", 10)

        main = tk.Frame(self, bg=BG); main.pack(fill="both", expand=True, padx=12, pady=12)

        # ── Panel Izquierdo (con scroll) ──
        left_container = tk.Frame(main, bg=BG, width=320); left_container.pack(side="left", fill="y", padx=(0, 12))
        left_container.pack_propagate(False)

        left_canvas = tk.Canvas(left_container, bg=BG, width=320, highlightthickness=0)
        left_scrollbar = tk.Scrollbar(left_container, orient="vertical", command=left_canvas.yview)
        left_canvas.configure(yscrollcommand=left_scrollbar.set)

        left_scrollbar.pack(side="right", fill="y")
        left_canvas.pack(side="left", fill="both", expand=True)

        left = tk.Frame(left_canvas, bg=BG)
        left_canvas.create_window((0, 0), window=left, anchor="nw", width=303)

        def _configurar_scroll_region(event=None):
            left_canvas.configure(scrollregion=left_canvas.bbox("all"))
        left.bind("<Configure>", _configurar_scroll_region)

        def _on_mousewheel(event):
            left_canvas.yview_scroll(-1 * (event.delta // 120), "units")
        left_canvas.bind("<Enter>", lambda e: left_canvas.bind_all("<MouseWheel>", _on_mousewheel))
        left_canvas.bind("<Leave>", lambda e: left_canvas.unbind_all("<MouseWheel>"))

        tk.Label(left, text="ARCHIVOS DEL PROYECTO", font=("Segoe UI", 10, "bold"), bg=BG, fg="#0f172a").pack(anchor="w")
        self.grupo_nombre_entry = tk.Entry(left, bg=ENTRY_BG, fg=TEXT, font=FONT_UI)
        self.grupo_nombre_entry.pack(fill="x", pady=5)
        self.grupo_nombre_entry.insert(0, "grupo_01")

        # Bastidor visual interactivo para nómina y grupo
        grupo_frame = tk.LabelFrame(left, text=" Grupo / Nómina del Curso ", font=("Segoe UI", 9, "bold"), bg=BG, fg="#0f172a", bd=1, relief="groove")
        grupo_frame.pack(fill="x", pady=(0, 10))

        self.lbl_grupo = tk.Label(grupo_frame, text="Proyecto: No configurado\nIntegrantes: Automáticos del PDF", font=("Segoe UI", 9), bg=BG, fg=TEXT, justify="left", anchor="w", wraplength=280)
        self.lbl_grupo.pack(anchor="w", padx=6, pady=4)

        tk.Button(grupo_frame, text="👥 Configurar Grupo / Nómina", font=("Segoe UI", 9, "bold"), bg=HIGHLIGHT, fg="white", relief="flat", cursor="hand2", command=self._configurar_grupo).pack(fill="x", padx=6, pady=(0, 6))

        campos = [
            ("Notebook (.ipynb):", self.ruta_notebook, [("Jupyter Notebook", "*.ipynb"), ("Todos", "*.*")]),
            ("Informe PDF:", self.ruta_informe, [("Archivos PDF", "*.pdf"), ("Todos", "*.*")]),
            ("Contribuciones PDF:", self.ruta_contribuciones, [("Archivos PDF", "*.pdf"), ("Todos", "*.*")])
        ]
        for lbl, var, ftypes in campos:
            tk.Label(left, text=lbl, bg=BG, fg=TEXT, font=FONT_UI).pack(anchor="w")
            row = tk.Frame(left, bg=BG); row.pack(fill="x")
            tk.Entry(row, textvariable=var, bg=ENTRY_BG, fg=TEXT, font=FONT_UI).pack(side="left", fill="x", expand=True)
            tk.Button(row, text="...", bg=HIGHLIGHT, fg="white", font=FONT_UI, command=lambda v=var, ft=ftypes: self._seleccionar(v, ft)).pack(side="right")

        tk.Label(left, text="📊 JSONs Previos (Calibración)", bg=BG, fg=TEXT, font=FONT_UI).pack(anchor="w", pady=(10, 0))
        json_frame = tk.Frame(left, bg=BG); json_frame.pack(fill="x")
        self.lb_estados = tk.Listbox(json_frame, font=("Segoe UI", 9), bg=ENTRY_BG, fg=TEXT, height=3)
        self.lb_estados.pack(side="left", fill="x", expand=True)
        sb = tk.Scrollbar(json_frame, command=self.lb_estados.yview); sb.pack(side="left", fill="y")
        self.lb_estados.configure(yscrollcommand=sb.set)

        json_btn_frame = tk.Frame(left, bg=BG); json_btn_frame.pack(fill="x", pady=(2, 10))
        tk.Button(json_btn_frame, text="+ Agregar", font=("Segoe UI", 9), bg=HIGHLIGHT, fg="white", command=self._agregar_json_estado).pack(side="left", padx=(0, 4))
        tk.Button(json_btn_frame, text="✕ Quitar", font=("Segoe UI", 9), bg="#475569", fg="white", command=self._quitar_json_estado).pack(side="left")

        tk.Label(left, text="🎯 Enfoque / Peticiones Especiales (IA):", bg=BG, fg=TEXT, font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(5, 0))
        self.txt_enfoque_global = tk.Text(left, height=4, font=("Segoe UI", 9), bg=ENTRY_BG, fg=TEXT)
        self.txt_enfoque_global.pack(fill="x", pady=(2, 10))
        self.txt_enfoque_global.insert("1.0", "Ej: Revisa con extremo rigor los límites clásicos en C2 y exige colores RGB reales en C3.")

        # ── Selector de Modelo Dinámico ──
        tk.Label(left, text="🤖 Modelo actual:", bg=BG, fg=TEXT, font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(5, 0))
        self.var_modelo = tk.StringVar(value=self.llm.config.get("model", GEMINI_MODEL))
        opciones_modelos = GEMINI_MODELS if self.llm.config.get("modo") == "gemini" else [self.llm.config.get("model", "Default")]
        self.menu_modelo = tk.OptionMenu(left, self.var_modelo, *opciones_modelos, command=self._cambiar_modelo)
        self.menu_modelo.config(bg=ENTRY_BG, font=("Segoe UI", 9))
        self.menu_modelo.pack(fill="x", pady=(2, 5))

        # ── Timeout ajustable en caliente ──
        timeout_row = tk.Frame(left, bg=BG); timeout_row.pack(fill="x", pady=(0, 10))
        tk.Label(timeout_row, text="⏱ Timeout (s):", bg=BG, fg=TEXT, font=("Segoe UI", 9)).pack(side="left")
        self._timeout_val = tk.StringVar(value=str(self.llm.config.get("timeout", TIMEOUT_API)))
        tk.Spinbox(timeout_row, from_=10, to=600, increment=10,
                   textvariable=self._timeout_val, width=6, font=("Segoe UI", 9),
                   bg="#fef3c7", fg="#92400e", relief="solid", bd=1).pack(side="left", padx=(6, 4))
        tk.Button(timeout_row, text="Aplicar", font=("Segoe UI", 8), bg="#475569", fg="white",
                  command=self._aplicar_timeout).pack(side="left")

        # ── Botones de acción en grilla 2×3 ──
        btn_grid = tk.Frame(left, bg=BG); btn_grid.pack(fill="x", pady=(5, 5))
        for i in range(2):
            btn_grid.columnconfigure(i, weight=1)

        btn_config = {"font": ("Segoe UI", 9, "bold"), "fg": "white"}

        self.btn_verificar = tk.Button(btn_grid, text="▶ VERIFICAR", bg="#10b981", **btn_config, command=self._verificar_contexto)
        self.btn_verificar.grid(row=0, column=0, sticky="ew", padx=2, pady=2)

        self.btn_evaluar = tk.Button(btn_grid, text="⚡ EVALUAR", bg="#059669", **btn_config, command=self._iniciar_evaluacion, state="disabled")
        self.btn_evaluar.grid(row=0, column=1, sticky="ew", padx=2, pady=2)

        self.btn_detener = tk.Button(btn_grid, text="🛑 DETENER", bg="#dc2626", **btn_config, command=self._cancelar_todo, state="disabled")
        self.btn_detener.grid(row=1, column=0, sticky="ew", padx=2, pady=2)

        self.btn_generar_reporte = tk.Button(btn_grid, text="📄 REPORTE", bg="#6366f1", **btn_config, command=self._generar_reporte, state="disabled")
        self.btn_generar_reporte.grid(row=1, column=1, sticky="ew", padx=2, pady=2)

        self.btn_nueva = tk.Button(btn_grid, text="🔄 NUEVA EVAL", bg="#475569", **btn_config, command=self._nueva_evaluacion, state="disabled")
        self.btn_nueva.grid(row=2, column=0, sticky="ew", padx=2, pady=2)

        self.btn_consolidado = tk.Button(btn_grid, text="📊 ACTA", bg="#64748b", **btn_config, command=self._generar_acta_consolidada, state="disabled")
        self.btn_consolidado.grid(row=2, column=1, sticky="ew", padx=2, pady=2)

        # Fila 3: botón de auditoría
        self.btn_auditar = tk.Button(btn_grid, text="🔍 AUDITAR", bg="#8b5cf6", **btn_config, command=self._auditar_inconsistencias_retroactivas)
        self.btn_auditar.grid(row=3, column=0, columnspan=2, sticky="ew", padx=2, pady=2)

        # ── Status label en tiempo real ──
        self.lbl_status = tk.Label(left, text="", font=("Segoe UI", 8), bg=BG, fg="#64748b", wraplength=290, justify="left")
        self.lbl_status.pack(anchor="w", pady=(2, 0))

        # ── Panel Derecho ──
        right = tk.Frame(main, bg=BG); right.pack(side="left", fill="both", expand=True)

        tk.Label(right, text="💬 CHAT Y ESTADO DE EVALUACIÓN", font=("Segoe UI", 10, "bold"), bg=BG, fg="#1e293b").pack(anchor="w", pady=(0, 5))

        self.chat_area = scrolledtext.ScrolledText(right, state="disabled", bg="#ffffff", fg="#1e293b", font=("Segoe UI", 10), wrap="word")
        self.chat_area.pack(fill="both", expand=True, pady=(0, 5))

        self.chat_area.tag_config("usuario", foreground="#2563eb", font=("Segoe UI", 10, "bold"))
        self.chat_area.tag_config("modelo",  foreground="#16a34a", font=("Segoe UI", 10))
        self.chat_area.tag_config("sistema", foreground="#64748b", font=("Segoe UI", 10, "bold"))
        self.chat_area.tag_config("error",   foreground="#dc2626")
        self.chat_area.tag_config("aviso",   foreground="#b45309")
        self.chat_area.tag_config("sync",    foreground="#d97706", font=("Segoe UI", 10, "bold"))

        self.progress = ttk.Progressbar(right, mode="indeterminate")
        self.progress.pack(fill="x", pady=(0, 5))

        input_frame = tk.Frame(right, bg=BG); input_frame.pack(fill="x")
        self.entry = tk.Text(input_frame, height=3, bg=ENTRY_BG, fg=TEXT, font=FONT_UI)
        self.entry.pack(side="left", fill="x", expand=True)
        self.btn_enviar = tk.Button(input_frame, text="ENVIAR", bg=HIGHLIGHT, fg="white", font=("Segoe UI", 10, "bold"), command=self._enviar_mensaje, state="disabled")
        self.btn_enviar.pack(side="right", padx=5)
        tk.Button(input_frame, text="🧹", font=("Segoe UI", 10), bg="#94a3b8", fg="white",
                  relief="flat", width=2, command=self._limpiar_chat).pack(side="right", padx=(0, 4))

    # ── Helpers UI ──────────────────────────────────────────────────────────

    def _seleccionar(self, var, filetypes=None):
        ruta = filedialog.askopenfilename(filetypes=filetypes if filetypes else [])
        if ruta: var.set(ruta)

    def _limpiar_chat(self):
        self.chat_area.configure(state="normal")
        self.chat_area.delete("1.0", "end")
        self.chat_area.configure(state="disabled")
        self._log("── Chat limpio. Registro de auditoría oculto. ──", "sistema")

    def _cambiar_modelo(self, nuevo_modelo):
        self.llm.config["model"] = nuevo_modelo
        self._log(f"🔄 Modelo cambiado en vivo a: {nuevo_modelo}", "sistema")

    def _configurar_grupo(self):
        """Abre la ventana de nómina compartiendo los datos en memoria para evitar recargas sucesivas."""
        dlg = DialogoGrupo(self)
        
        # Si ya hay una nómina cargada en memoria, poblar el diálogo automáticamente
        if self.nomina_estudiantes:
            dlg._estudiantes_cargados = list(self.nomina_estudiantes)
            dlg._csv_path.set(self.ruta_csv_nomina)
            for e in dlg._estudiantes_cargados:
                dlg._listbox.insert("end", f"{e['apellido']}, {e['nombre']} ({e['rol']})")

        self.wait_window(dlg)
        if dlg.result:
            self.nomina_estudiantes = dlg._estudiantes_cargados
            self.ruta_csv_nomina = dlg._csv_path.get()
            self.info_grupo = dlg.result
            
            # Guardar ID registrado
            self.info_grupo["id_registrado"] = self.grupo_nombre_entry.get().strip()
            
            exp = dlg.result["exp"]
            informe_ruta = self.ruta_informe.get().strip()
            if not dlg.result["estudiantes"] and informe_ruta:
                try:
                    txt_pdf = self.parser.leer_archivo(Path(informe_ruta))
                    ests_pdf = self.parser.extraer_estudiantes_del_pdf(txt_pdf)
                    if ests_pdf:
                        for idx_e, e_pdf in enumerate(ests_pdf):
                            e_pdf['id'] = idx_e + 1
                            e_pdf['display'] = f"{e_pdf['apellido']}, {e_pdf['nombre']}"
                        self.info_grupo["estudiantes"] = ests_pdf
                except Exception as e:
                    self._log(f"⚠ Fallo al extraer del PDF: {e}", "error")

            ests = self.info_grupo["estudiantes"]
            nombres = ", ".join(e["display"] for e in ests) if ests else "Sin estudiantes seleccionados"
            self.lbl_grupo.configure(text=f"Proyecto: {exp}\nIntegrantes: {nombres}")
            self._log(f"✓ Grupo establecido - {exp}", "sistema")

    def _aplicar_timeout(self):
        try:
            nuevo = int(self._timeout_val.get().strip())
            if nuevo < 10: raise ValueError
            self.llm.config["timeout"] = nuevo
            self._log(f"⏱ Timeout cambiado en vivo a {nuevo} s", "sistema")
        except ValueError:
            import tkinter.messagebox as mb
            mb.showerror("Error", "El timeout debe ser un número entero ≥ 10 segundos.")

    def _agregar_json_estado(self):
        rutas = filedialog.askopenfilenames(title="Seleccionar reportes JSON", filetypes=[("Reportes JSON", "*.json"), ("Todos", "*.*")])
        for r in rutas:
            if r and r not in self.rutas_estado_prev:
                self.rutas_estado_prev.append(r)
                self.lb_estados.insert("end", Path(r).name)

    def _quitar_json_estado(self):
        for i in reversed(list(self.lb_estados.curselection())):
            self.lb_estados.delete(i)
            self.rutas_estado_prev.pop(i)

    def _log(self, texto: str, tag="sistema"):
        """Thread-safe: redirige al hilo principal si es necesario."""
        if threading.current_thread() is not threading.main_thread():
            self.after(0, self._log, texto, tag)
            return
        self.chat_area.configure(state="normal")
        self.chat_area.insert("end", texto + "\n", tag)
        self.chat_area.see("end")
        self.chat_area.configure(state="disabled")

    def _set_status(self, texto: str):
        """Actualiza el label de estado en tiempo real."""
        if threading.current_thread() is not threading.main_thread():
            self.after(0, self._set_status, texto)
            return
        self.lbl_status.configure(text=texto)

    def _mostrar_progreso(self, activo: bool):
        if threading.current_thread() is not threading.main_thread():
            self.after(0, self._mostrar_progreso, activo)
            return
        if activo: self.progress.start(12)
        else: self.progress.stop()

    # ── Carga de archivos ───────────────────────────────────────────────────

    def _cargar_archivos(self) -> bool:
        self.archivos.clear()
        obligatorios = [("notebook", self.ruta_notebook, "Notebook (.ipynb)"), ("informe", self.ruta_informe, "Informe técnico (.pdf)")]
        
        # Validación de dependencia crítica PyMuPDF antes de cargar cualquier PDF
        ruta_informe_str = self.ruta_informe.get().strip()
        if ruta_informe_str and Path(ruta_informe_str).suffix.lower() == ".pdf" and fitz is None:
            messagebox.showerror(
                "Falta Dependencia Crítica",
                "No se ha detectado la librería 'PyMuPDF' (fitz) instalada en este entorno.\n\n"
                "Para evaluar este informe en formato PDF, instala la librería en tu terminal:\n"
                "pip install pymupdf\n\n"
                "El flujo de carga se ha cancelado para prevenir fallos."
            )
            return False

        for clave, var, nombre in obligatorios:
            ruta_str = var.get().strip()
            if not ruta_str or not Path(ruta_str).exists():
                self._log(f"✗ Falta o no existe: {nombre}", "error")
                return False
            try:
                self.archivos[clave + "_raw"] = Path(ruta_str).read_text(encoding="utf-8", errors="replace")
                if clave == "notebook":
                    self.archivos["notebook_clean"] = self.parser.leer_notebook(Path(ruta_str), filtrar_outputs=self._filtrar_outputs_nb)
                else:
                    self.archivos[clave] = self.parser.leer_archivo(Path(ruta_str))
                    self.nombres_estudiantes = self.parser.extraer_nombres_pdf(self.archivos[clave])
            except Exception as e:
                self._log(f"✗ Error cargando {nombre}: {e}", "error")
                return False

        if self.ruta_contribuciones.get().strip():
            rc = Path(self.ruta_contribuciones.get().strip())
            if rc.exists():
                if rc.suffix.lower() == ".pdf" and fitz is None:
                    self._log("⚠ Advertencia: El archivo de contribuciones es un PDF, pero PyMuPDF no está disponible.", "aviso")
                else:
                    self.archivos["contribuciones"] = self.parser.leer_archivo(rc)
                    self.info_contribuciones = self.parser.extraer_info_contribuciones(self.archivos["contribuciones"])
        return True

    def _construir_mensaje_inicial(self) -> str:
        info_celdas = self.parser.contar_celdas_markdown(self.archivos.get("notebook_raw", ""))
        info_figuras = self.parser.buscar_menciones_figuras(self.archivos.get("informe", ""))
        info_historial = self.parser.resumir_estados_previos(self.rutas_estado_prev)
        partes = [
            "Iniciamos el proceso de evaluación de Mecánica Cuántica Computacional.",
            f"=== METADATOS EXPERIMENTALES ===\n- {info_figuras}\n- {info_celdas}",
            f"{info_historial}"
        ]
        return "\n\n".join(partes)

    # ── Verificar contexto ──────────────────────────────────────────────────

    def _verificar_contexto(self):
        self._log("\n── CARGANDO ARCHIVOS ──", "sistema")
        if not self._cargar_archivos(): return

        self.historial_calibracion_evaluaciones.clear()
        for r in self.rutas_estado_prev:
            p = Path(r)
            data = DocumentParser.parsear_archivo_calibracion(p)
            if data and "criterios" in data:
                for cr in data["criterios"]:
                    self.historial_calibracion_evaluaciones.append({
                        "grupo": data["grupo"],
                        "id": cr["id"],
                        "puntaje": cr["puntaje"],
                        "justificacion": cr["justificacion"]
                    })

        restriccion_inicial = self.txt_enfoque_global.get("1.0", tk.END).strip()
        cabecera_informe = self.parser.extraer_cabecera_pdf(self.archivos["informe"])
        contenido_informe = self.archivos.get("informe", "[Informe no disponible]")
        contenido_notebook = self.archivos.get("notebook_clean", "[Notebook no disponible]")
        contenido_contribuciones = self.archivos.get("contribuciones", "")

        # ── Contexto LIVIANO para evaluación por criterios ──
        # Solo metadatos + cabecera (sin contenido de archivos)
        partes_meta = [
            self._construir_mensaje_inicial(),
            f"=== CABECERA DEL INFORME PDF ===\n{cabecera_informe}",
        ]
        if contenido_contribuciones:
            partes_meta.append(f"=== DECLARACIÓN DE CONTRIBUCIONES ===\n{contenido_contribuciones[:3000]}")
        if restriccion_inicial and restriccion_inicial != "Ej: Revisa con extremo rigor los límites clásicos en C2 y exige colores RGB reales en C3.":
            partes_meta.append(f"=== DIRECTRICES DEL EVALUADOR DOCENTE ===\n{restriccion_inicial}")

        self.contexto_base = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": "\n\n".join(partes_meta)}
        ]

        # ── Contexto COMPLETO para lectura única del modelo ──
        content_limit = 240000
        total_meta = len(self._construir_mensaje_inicial()) + len(cabecera_informe)
        if total_meta >= content_limit:
            informe_limit = notebook_limit = 0
        else:
            disponible = content_limit - total_meta
            informe_limit = min(len(contenido_informe), disponible // 2)
            notebook_limit = min(len(contenido_notebook), disponible // 2)

        partes_lectura = [
            self._construir_mensaje_inicial(),
            f"=== CABECERA DEL INFORME PDF ===\n{cabecera_informe}",
            f"=== CONTENIDO DEL INFORME PDF (truncado) ===\n{contenido_informe[:informe_limit]}",
            f"=== CONTENIDO DEL NOTEBOOK (.ipynb) (truncado) ===\n{contenido_notebook[:notebook_limit]}",
        ]
        if contenido_contribuciones:
            partes_lectura.append(f"=== DECLARACIÓN DE CONTRIBUCIONES ===\n{contenido_contribuciones[:3000]}")
        if restriccion_inicial and restriccion_inicial != "Ej: Revisa con extremo rigor los límites clásicos en C2 y exige colores RGB reales en C3.":
            partes_lectura.append(f"=== DIRECTRICES DEL EVALUADOR DOCENTE ===\n{restriccion_inicial}")
        info_historial = self.parser.resumir_estados_previos(self.rutas_estado_prev)
        if info_historial:
            partes_lectura.append(info_historial)

        self.messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": "\n\n".join(partes_lectura)},
            {"role": "user", "content": PROMPT_LECTURA}
        ]

        total_chars = sum(len(m.get("content", "")) for m in self.messages)
        self._log(f"📦 Contexto preparado: ~{total_chars // 4:,} tokens estimados. Enviando al modelo...", "sistema")

        self._mostrar_progreso(True)
        self._set_status("Leyendo documentos...")
        self.btn_verificar.configure(state="disabled")

        def worker():
            try:
                resp = self.llm.llamar(self.messages)
                self.after(0, lambda r=resp: self._post_verificacion(r))
            except Exception as e:
                self.after(0, lambda err=str(e): self._fallo_verificacion(err))

        threading.Thread(target=worker, daemon=True).start()

    def _fallo_verificacion(self, error_msg: str):
        """Limpia el estado y bloquea los controles de evaluación tras un fallo en el hilo secundario."""
        self.sesion_activa = False
        self._mostrar_progreso(False)
        self._set_status("❌ Error al conectar con el modelo.")
        self._log(f"✗ Error de conexión: {error_msg}", "error")
        self.btn_verificar.configure(state="normal")
        self.btn_evaluar.configure(state="disabled")
        self.btn_enviar.configure(state="disabled")

    def _post_verificacion(self, respuesta: str):
        # Mutación de estado e histórico delegada de forma segura al hilo principal
        self.messages.append({"role": "assistant", "content": respuesta})
        self.contexto_base.append({"role": "user", "content": PROMPT_LECTURA})
        self.contexto_base.append({"role": "assistant", "content": respuesta})

        self._mostrar_progreso(False)
        self._set_status("✔ Contexto verificado. Listo para evaluar.")
        m = re.search(r'(?m)^INTEGRANTES\s*:\s*(.+)$', respuesta)
        if m: 
            self.nombres_estudiantes = m.group(1).strip()
        self._log(respuesta, "modelo")
        self._log("\n✔ Lectura de contexto completada. Si ya anotaste tus observaciones (ej. animaciones C3) en el cuadro de 'Enfoque Global', no necesitas hacer nada en el chat. Presiona '⚡ EVALUAR CRITERIOS' para iniciar.", "aviso")
        self.sesion_activa = True
        self.btn_enviar.configure(state="normal")
        self.btn_evaluar.configure(state="normal")
        self.btn_nueva.configure(state="normal")
        self.btn_verificar.configure(state="normal")

    # ── Evaluación encadenada (NUEVO en v6) ────────────────────────────────

    def _iniciar_evaluacion(self):
        self.btn_evaluar.configure(state="disabled")
        self.cancelar_evaluacion = False
        self.cancelar_todo = False
        if not self.sesion_activa:
            self.resultados_criterios.clear()
        self._log("\n── INICIANDO EVALUACIÓN HÍBRIDA POR SLICING ──", "sistema")

        self.btn_evaluar.configure(
            text="🛑 CANCELAR EVALUACIÓN",
            bg="#dc2626",
            command=self._cancelar_proceso_evaluacion,
            state="normal"
        )
        self.btn_detener.configure(state="normal")
        self.btn_verificar.configure(state="disabled")
        self.btn_nueva.configure(state="disabled")
        self._mostrar_progreso(True)

        # Lanzar el primer criterio; los siguientes se encadenan
        self._evaluar_siguiente_criterio(0)

    def _cancelar_proceso_evaluacion(self):
        """Cancelación suave: espera que el criterio actual termine."""
        if not messagebox.askyesno("Confirmar cancelación",
            "¿Estás seguro de que deseas cancelar la evaluación?\n"
            "Los criterios ya evaluados se conservarán."):
            return
        self.cancelar_evaluacion = True
        self._log("\n⏳ Cancelación solicitada. Terminará después del criterio actual...", "aviso")
        self._set_status("⏳ Cancelando...")
        self.btn_evaluar.configure(state="disabled")
        self.btn_detener.configure(state="disabled")

    def _cancelar_todo(self):
        """Cancelación dura: detiene incluso si hay una llamada HTTP en curso (el hilo morirá al finalizar)."""
        if not messagebox.askyesno("Confirmar detención total",
            "¿Estás seguro de que deseas detener todo el proceso?\n"
            "Esto puede dejar la evaluación en un estado incompleto."):
            return
        self.cancelar_evaluacion = True
        self.cancelar_todo = True
        self.btn_detener.configure(state="disabled")
        self._log("\n🛑 PROCESO DETENIDO POR EL USUARIO.", "error")
        self._set_status("🛑 Detenido por el usuario.")
        self.after(0, self._restaurar_botones_post_evaluacion)

    def _restaurar_botones_post_evaluacion(self):
        self._mostrar_progreso(False)
        self.btn_evaluar.configure(
            text="⚡ EVALUAR CRITERIOS",
            bg="#059669",
            command=self._iniciar_evaluacion,
            state="normal"
        )
        self.btn_detener.configure(state="disabled")
        self.btn_verificar.configure(state="normal")
        self.btn_nueva.configure(state="normal")
        if self.resultados_criterios:
            self.btn_generar_reporte.configure(state="normal")
            self.btn_consolidado.configure(state="normal")

    def _evaluar_siguiente_criterio(self, idx: int):
        """
        Evalúa el criterio en posición `idx` y programa el siguiente con after().
        Esto permite que la UI responda a cancelaciones entre criterios.
        """
        # ── Chequeo de cancelación ANTES de cada criterio ──
        if self.cancelar_evaluacion or self.cancelar_todo:
            self._log("\n🛑 Evaluación interrumpida por el usuario.", "error")
            self._restaurar_botones_post_evaluacion()
            return

        total = len(CRITERIOS_PROYECTO)
        if idx >= total:
            # Todos los criterios completados
            self.after(200, self._finalizar_evaluacion)
            return

        crit = CRITERIOS_PROYECTO[idx]
        self._set_status(f"Evaluando {crit['id']} ({idx + 1}/{total})...")
        self._log(f"\n⏳ [{idx + 1}/{total}] Evaluando {crit['id']}: {crit['nombre']}...", "sistema")

        enfoque_global = self.txt_enfoque_global.get("1.0", tk.END).strip()

        # Slicing quirúrgico
        sec_pdf = self.parser.extraer_seccion_informe(self.archivos["informe"], crit["id"])
        sec_nb  = self.parser.extraer_celdas_ipynb_por_criterio(self.archivos["notebook_raw"], crit["id"])

        # Construir prompt con slices (el enfoque global lo inyectaremos más abajo para que no se pierda)
        msgs = construir_prompt_criterio(crit, self.contexto_base, "")
        último = msgs[-1]["content"]
        punto_insercion = último.find("Responde EXCLUSIVAMENTE")
        if punto_insercion == -1:
            punto_insercion = len(último)

        # Inyectar criterios ya evaluados (anti doble-penalización)
        evaluados_txt = ""
        if self.resultados_criterios:
            evaluados_txt = "\n=== CRITERIOS YA EVALUADOS EN ESTA SESIÓN (para evitar doble penalización) ===\n"
            for prev_res in self.resultados_criterios:
                if prev_res["id"] == crit["id"]:
                    continue  # no incluir el criterio que se está evaluando ahora
                evaluados_txt += (
                    f"- {prev_res['id']} ({prev_res['nombre']}): "
                    f"{prev_res['puntaje']}/{prev_res['maximo']} pts.\n"
                    f"  Justificación: {prev_res['justificacion']}\n"
                    f"  Razonamiento Interno: {prev_res['razonamiento_interno']}\n"
                )
            evaluados_txt += (
                "REGLA DE ORO INQUEBRANTABLE (EVITAR DOBLE PENALIZACIÓN): Si un error (ej. discontinuidad, falta de rango, error de código) ya justificó un descuento "
                "en CUALQUIER criterio anterior detallado arriba, ESTÁ TOTALMENTE PROHIBIDO volver a mencionarlo o descontar puntos por ese mismo error aquí. "
                "Ignora ese fallo para este criterio asumiendo que ya fue cobrado. NO uses excusas de 'perspectiva' o 'enfoque' para cobrarlo dos veces.\n\n"
            )

        # Inyectar calibración histórica
        calibracion_txt = ""
        historico_criterio = [h for h in self.historial_calibracion_evaluaciones if h["id"] == crit["id"]]
        if historico_criterio:
            calibracion_txt = "\n=== HISTORIAL DE CALIBRACIÓN PARA ESTE CRITERIO ===\n"
            calibracion_txt += "Utiliza los siguientes puntajes como referencia EXACTA de escala:\n"
            for h in historico_criterio:
                calibracion_txt += f"- {h['grupo']}: obtuvo {h['puntaje']} / {crit['maximo']} pts.\n  Contexto: {h['justificacion'][:200]}...\n"
            calibracion_txt += "AUDITORÍA OBLIGATORIA: Extrae una lista de todos los errores mencionados en los contextos de arriba (ej: ausencia de referencias cruzadas, formato de archivos, discontinuidad). Tienes que BUSCAR ACTIVAMENTE si este grupo en particular cometió esos mismos errores. Si los cometió, APLICA EL MISMO DESCUENTO. Es tu deber penalizar los mismos errores con la misma dureza.\n"
            calibracion_txt += "REGLAS DE CONSISTENCIA DE PUNTAJES:\n"
            calibracion_txt += "- El puntaje que asignes debe ser CONSISTENTE con grupos previos que tuvieron errores similares.\n"
            calibracion_txt += "- Si el puntaje difiere en más de 3 pts del promedio de los precedentes listados arriba, DEBES justificar la diferencia explícitamente en el campo 'razonamiento_interno'.\n"
            calibracion_txt += "- NO es aceptable asignar puntajes más altos sin una razón verificable en el código o informe.\n\n"

        enfoque_txt = ""
        if enfoque_global:
            enfoque_txt = f"\n=== DIRECTRIZ DOCENTE OBLIGATORIA ===\nEl profesor ha señalado estos errores. Sanciónalos en el criterio MÁS ADECUADO, pero NUNCA MÁS DE UNA VEZ. Si ya cobraste uno de estos errores en un criterio anterior (ver lista abajo), está ESTRICTAMENTE PROHIBIDO volver a cobrarlo aquí:\n\"{enfoque_global}\"\n\n"

        contexto_slice = (
            f"\n=== EVIDENCIA RELEVANTE (extraída automáticamente) ===\n"
            f"[Segmento del informe PDF para este criterio]:\n{sec_pdf}\n\n"
            f"[Celdas del notebook asociadas a este criterio]:\n{sec_nb}\n\n"
            f"{calibracion_txt}"
            f"{enfoque_txt}"
            f"{evaluados_txt}"
        )
        msgs[-1]["content"] = último[:punto_insercion] + contexto_slice + último[punto_insercion:]

        def worker():
            if self.cancelar_todo: return
            datos_iniciales = None
            try:
                # --- PASO 1: Propuesta Inicial ---
                for intento in range(3):
                    if self.cancelar_todo: return
                    try:
                        resp = self.llm.llamar(msgs)
                        datos_iniciales = _parsear_json_llm(resp)
                        break
                    except ValueError:
                        if intento < 2:
                            self._log(f" ⚠ Error de formato JSON para {crit['id']}. Reintentando ({intento + 1}/2)...", "aviso")
                            time.sleep(1)
                        else:
                            self._log(f" ⚠ Fallo definitivo al parsear JSON para {crit['id']}. Usando fallback (0 pts).", "error")
                            datos_iniciales = {"id": crit["id"], "puntaje": 0.0, "justificacion": "No se pudo extraer una evaluación válida.", "razonamiento_interno": "Fallback técnico."}
                    except Exception as e:
                        self._log(f" ✗ Error al evaluar {crit['id']}: {e}", "error")
                        datos_iniciales = {"id": crit["id"], "puntaje": 0.0, "justificacion": f"Error de red: {str(e)[:120]}", "razonamiento_interno": f"Error: {str(e)[:200]}"}
                        break

                if self.cancelar_todo or datos_iniciales is None: return

                # --- PASO 2: Consulta de Jurisprudencia ---
                tag = self._extraer_tag_falencia(datos_iniciales.get("razonamiento_interno", ""))
                if tag:
                    precedentes = self.indice_auditoria.get(crit["id"], {}).get(tag, [])
                    if precedentes:
                        hist_txt = "\n".join([f"- {p['grupo']}: {p['puntaje']} pts ({p['justificacion'][:100]}...)" for p in precedentes])
                        audit_prompt = (
                            f"\n\n🚨 ALERTA DE CONSISTENCIA:\n"
                            f"Has detectado la falencia: '{tag}'.\n"
                            f"En grupos anteriores con este MISMO error, la penalización fue:\n{hist_txt}\n"
                            f"Tu propuesta actual es {datos_iniciales['puntaje']} pts. "
                            f"AJUSTA el puntaje y la justificación para ser consistente con estos precedentes."
                        )
                        msgs.append({"role": "assistant", "content": resp})
                        msgs.append({"role": "user", "content": audit_prompt})
                        resp_final = self.llm.llamar(msgs)
                        datos_iniciales = _parsear_json_llm(resp_final)

                if not self.cancelar_todo:
                    self.after(0, lambda d=datos_iniciales, c=crit, i=idx: self._registrar_criterio(d, c, i))
            except Exception as e:
                self._log(f" ✗ Error en flujo de auditoría {crit['id']}: {e}", "error")

        threading.Thread(target=worker, daemon=True).start()

    def _registrar_criterio(self, datos: dict, crit: dict, idx: int):
        if any(c["id"] == crit["id"] for c in self.resultados_criterios):
            return
        if not isinstance(datos, dict):
            datos = {}

        pts = min(float(datos.get("puntaje", 0)), float(crit["maximo"]))
        just_raw = datos.get("justificacion", "")
        resultado = {
            "id": crit["id"], "nombre": crit["nombre"], "maximo": crit["maximo"],
            "puntaje": pts,
            "justificacion": self._sanitizar_justificacion(just_raw, float(crit["maximo"]), pts),
            "razonamiento_interno": datos.get("razonamiento_interno", "")
        }
        # Actualizar si ya existe (reevaluación), si no agregar
        idx_existente = next((i for i, c in enumerate(self.resultados_criterios) if c["id"] == crit["id"]), None)
        if idx_existente is not None:
            self.resultados_criterios[idx_existente] = resultado
        else:
            self.resultados_criterios.append(resultado)

        self.messages.append({"role": "user", "content": f"Evaluado {crit['id']}"})
        self.messages.append({"role": "assistant", "content": json.dumps(datos, ensure_ascii=False, indent=2)})

        self._auditar_consistencia(resultado)

        msg_ui = f"✅ {resultado['id']}: {resultado['puntaje']} / {resultado['maximo']} pts.\n    ↳ {resultado['justificacion']}"
        self._log(msg_ui, "modelo")

        # Encadenar el siguiente criterio
        if not self.cancelar_todo:
            self.after(300, lambda: self._evaluar_siguiente_criterio(idx + 1))
        else:
            self._restaurar_botones_post_evaluacion()

    @staticmethod
    def _extraer_tag_falencia(razonamiento: str) -> str:
        if not razonamiento:
            return "general"
        if "puntaje completo" in razonamiento.lower():
            return None
        m = re.search(r'-\d+(\.\d+)?\s*pts\s*(?:por|debido a)?\s*(.+?)(?:\.|;|$)', razonamiento, re.IGNORECASE)
        return m.group(2).strip().lower() if m else None

    def _cargar_indice_auditoria(self):
        idx_path = Path("auditoria_maestra.json")
        if idx_path.exists():
            try:
                self.indice_auditoria = json.loads(idx_path.read_text(encoding="utf-8"))
                self._log("✓ Índice de auditoría maestra cargado exitosamente.", "sistema")
            except Exception as e:
                self._log(f"⚠ Error cargando índice de auditoría: {e}", "error")
        else:
            self._log("ℹ️ No se encontró auditoria_maestra.json. Intentando generarlo desde archivos existentes...", "sistema")
            self._generar_indice_inicial()

    def _generar_indice_inicial(self):
        ruta_base = Path(self.ruta_informe.get()).parent if self.ruta_informe.get() else Path(".")
        archivos = list(ruta_base.glob("estado_grupo_*.json"))
        if not archivos:
            self._log("⚠ No se encontraron archivos estado_grupo_*.json para indexar.", "aviso")
            return
        index = {}
        for f in archivos:
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                criterios = data.get("criterios", [])
                lista = criterios.values() if isinstance(criterios, dict) else criterios
                for c in lista:
                    if not isinstance(c, dict): continue
                    razonamiento = c.get("razonamiento_interno", "")
                    tag = self._extraer_tag_falencia(razonamiento)
                    if not tag: continue
                    cid = c.get("id", "C?")
                    if cid not in index: index[cid] = {}
                    if tag not in index[cid]: index[cid][tag] = []
                    index[cid][tag].append({
                        "grupo": data.get("grupo", f.stem),
                        "puntaje": c.get("puntaje", 0),
                        "justificacion": c.get("justificacion", "")[:100]
                    })
            except Exception as e:
                self._log(f"⚠ Error leyendo {f.name}: {e}", "aviso")
        idx_path = Path("auditoria_maestra.json")
        idx_path.write_text(json.dumps(index, indent=2, ensure_ascii=False), encoding="utf-8")
        self.indice_auditoria = index
        self._log(f"✓ Índice maestro generado desde {len(archivos)} archivo(s). {sum(len(t) for t in index.values())} falencia(s) indexada(s).", "sistema")

    def _actualizar_indice_auditoria(self, resultado: dict):
        idx_path = Path("auditoria_maestra.json")
        data = json.loads(idx_path.read_text(encoding="utf-8")) if idx_path.exists() else {}
        cid = resultado["id"]
        tag = self._extraer_tag_falencia(resultado.get("razonamiento_interno", ""))
        if not tag:
            return
        entry = {
            "grupo": self.grupo_nombre_entry.get() or "desconocido",
            "puntaje": resultado["puntaje"],
            "justificacion": resultado.get("justificacion", "")[:200]
        }
        if cid not in data:
            data[cid] = {}
        if tag not in data[cid]:
            data[cid][tag] = []
        data[cid][tag].append(entry)
        idx_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        self.indice_auditoria = data

    def _auditar_inconsistencias_retroactivas(self):
        idx_path = Path("auditoria_maestra.json")
        if not idx_path.exists(): return
        try:
            data = json.loads(idx_path.read_text(encoding="utf-8"))
            hallazgos = 0
            for cid, tags in data.items():
                for tag, lista in tags.items():
                    pts_list = [d["puntaje"] for d in lista if "puntaje" in d]
                    if len(pts_list) > 1 and max(pts_list) - min(pts_list) > 5:
                        self._log(f"⚠ Discrepancia en {cid} / '{tag[:60]}...' — "
                                  f"penalizaciones entre {min(pts_list)} y {max(pts_list)} pts ({len(pts_list)} casos).", "aviso")
                        hallazgos += 1
            if hallazgos == 0:
                self._log("✔ Auditoría retroactiva: sin discrepancias significativas (>5 pts).", "sistema")
            else:
                self._log(f"🔍 Auditoría retroactiva completada: {hallazgos} discrepancia(s) encontrada(s).", "sistema")
        except Exception as e:
            self._log(f"⚠ Error escaneando auditoría retroactiva: {e}", "aviso")

    def _auditar_consistencia(self, resultado: dict):
        if not self.historial_calibracion_evaluaciones: return
        precedentes = [h for h in self.historial_calibracion_evaluaciones if h["id"] == resultado["id"]]
        if not precedentes: return
        tag = self._extraer_tag_falencia(resultado.get("razonamiento_interno", ""))
        relevantes = [p for p in precedentes if any(
            self._extraer_tag_falencia(p.get("razonamiento_interno", "")) == tag
            for _ in [1]
        )]
        if not relevantes:
            relevantes = precedentes
        self._log(f"\n{'='*20} AUDITORÍA: {resultado['id']} {'='*20}", "sync")
        self._log(f"Tag detectado: {tag}", "sync")
        self._log(f"Precedentes con misma falencia: {len(relevantes)} — " +
                  ", ".join(f"{p['grupo']} ({p['puntaje']} pts)" for p in relevantes), "sync")
        promedio = sum(float(p["puntaje"]) for p in relevantes) / len(relevantes)
        actual = float(resultado["puntaje"])
        delta = actual - promedio
        if abs(delta) >= 3.0:
            direccion = "supera" if delta > 0 else "inferior a"
            self._log(
                f"[AUDITORÍA] {resultado['id']}: promedio histórico {promedio:.1f} pts → "
                f"este grupo {actual:.1f} pts (Δ = {delta:+.1f}). El puntaje es {direccion} "
                f"la media histórica. Verifica consistencia.", "sync"
            )
        self._log(f"{'='*56}", "sync")

    def _actualizar_comentario_final_ui(self, comentario_nuevo: str):
        """Callback seguro para escribir el comentario final desde el hilo principal."""
        self.comentario_final = comentario_nuevo
        self._log(f"📋 COMENTARIO FINAL:\n{comentario_nuevo}", "sistema")
        # El pulido ortográfico ha sido removido de aquí para ejecutarse diferido al guardar el reporte

    def _corregir_ortografia_reporte_completo(self, callback=None):
        """Lanza el pulido ortográfico asíncrono con control estricto de timeout (45 segundos)."""
        self._mostrar_progreso(True)
        self._set_status("Revisando ortografía del reporte...")
        texto_reporte = self._construir_texto_reporte()
        
        self._log("⏳ Iniciando pulido ortográfico y gramatical asíncrono del reporte final...", "sistema")
        
        prompt = (
            "Corrige exclusivamente los errores de ortografía, tildes, redacción y gramática de la retroalimentación "
            "del siguiente reporte de evaluación de física. "
            "NO cambies el sentido, NO agregues justificaciones ni elimines puntajes, cifras o nombres. "
            "Devuelve el reporte completo corregido, sin notas, comillas, explicaciones ni comentarios antes ni después.\n\n"
            f"{texto_reporte}"
        )

        resultado = {"texto": None, "error": None}
        evento = threading.Event()
        timeout_limite = 45 # 45 segundos para responder a contextos pesados de 40k tokens

        def worker_llm():
            try:
                # Duplicamos la config temporalmente bajando el timeout si hiciera falta
                config_temp = dict(self.llm.config)
                config_temp["timeout"] = timeout_limite
                llm_rapido = type(self.llm)(config=config_temp)
                resultado["texto"] = llm_rapido.llamar([{"role": "user", "content": prompt}])
            except Exception as e:
                resultado["error"] = e
            finally:
                evento.set()

        def monitor_timeout():
            # Esperar a que el hilo del LLM responda o que transcurra el timeout de 45 segundos
            completado = evento.wait(timeout=timeout_limite + 3)
            if not completado or resultado["texto"] is None:
                motivo = str(resultado["error"]) if resultado["error"] else "tiempo de espera del modelo superado (45s)"
                self.after(0, lambda: self._log(f"⚠ Pulido ortográfico con IA omitido ({motivo}). Aplicando corrector local offline de contingencia...", "aviso"))
                # Aplicamos el corrector ortográfico y limpiador offline local sobre las justificaciones directamente
                self._texto_reporte_corregido = LocalAcademicCorrector.corregir(texto_reporte)
            else:
                self._texto_reporte_corregido = resultado["texto"]
                self.after(0, lambda: self._log("✓ Pulido ortográfico y gramatical de la IA completado con éxito.", "sistema"))
            
            self.after(0, lambda: self._mostrar_progreso(False))
            self.after(0, lambda: self._set_status("✔ Listo para guardar."))
            
            # Ejecutar el callback en el hilo principal si está definido
            if callback:
                self.after(0, callback)

        threading.Thread(target=worker_llm, daemon=True).start()
        threading.Thread(target=monitor_timeout, daemon=True).start()

    def _generar_comentario_final(self):
        """Genera un comentario final personalizado vía LLM basado en los puntajes obtenidos."""
        if not self.resultados_criterios:
            return
        total, nota = self._recalcular_puntajes(silencio=True)
        partes = [
            "Genera un COMENTARIO FINAL personalizado (2-3 líneas) para este grupo de estudiantes de Física Moderna. Los puntajes obtenidos son:"
        ]
        for c in self.resultados_criterios:
            partes.append(f"- {c['id']} ({c['nombre']}): {c['puntaje']}/{c['maximo']} — {c['justificacion'][:120]}...")
        partes.append(f"Total: {total}/100 -> Nota final: {nota}/7.0")
        partes.append("")
        partes.append("REGLAS ESTRICTAS:")
        partes.append("1. Sé REALISTA: si hay fallas graves, reconócelas. NO finjas que todo fue excelente.")
        partes.append("2. Sé CONSTRUCTIVO: destaca lo positivo pero menciona brevemente las áreas que más necesitan mejora.")
        partes.append("3. Sé CONCRETO: el tono debe ser profesional pero cálido, y el contenido específico al proyecto.")
        partes.append("4. NO uses frases genéricas vacías. El comentario debe ser DISTINTO para cada grupo según su desempeño real.")
        partes.append("5. Responde SOLO el texto del comentario, sin introducciones, comillas ni formato. Máximo 3 líneas.")

        def worker():
            try:
                msgs = [{"role": "user", "content": "\n".join(partes)}]
                resp = self.llm.llamar(msgs)
                comentario = resp.strip().strip('"').strip("'").strip()
                if comentario:
                    self.after(0, lambda c=comentario: self._actualizar_comentario_final_ui(c))
            except Exception:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _finalizar_evaluacion(self):
        self._mostrar_progreso(False)
        self._set_status("✔ Evaluación completa.")
        self._restaurar_botones_post_evaluacion()
        self._recalcular_puntajes()
        self._generar_comentario_final()

    def _recalcular_puntajes(self, silencio=False) -> tuple:
        with self.lock:
            puntaje_total = 0.0
            for c in self.resultados_criterios:
                c["puntaje"] = max(0.0, min(float(c["maximo"]), float(c["puntaje"])))
                puntaje_total += c["puntaje"]
        nota_final = round((puntaje_total * 6.0 / 100.0) + 1.0, 1)
        if not silencio:
            self._log(f"   ↳ Calificación recalculada: {nota_final}/7.0 ({puntaje_total}/100 pts)", "sync")
        return puntaje_total, nota_final

    # ── Chat ────────────────────────────────────────────────────────────────

    def _enviar_mensaje(self):
        if self.propuesta_pendiente:
            self._log(f"⚠ Acción bloqueada: Existe una propuesta pendiente para el criterio {self.propuesta_pendiente.get('id')}. Confirma o rechaza la ventana emergente.", "aviso")
            return
        texto = self.entry.get("1.0", tk.END).strip()
        if texto.lower() == "descartar propuesta":
            self.propuesta_pendiente = None
            self._log(" ℹ️ Propuesta anterior descartada. El sistema está limpio.", "sistema")
            return
        if not texto: return
        self.entry.delete("1.0", tk.END)
        self._log(f"\nTú: {texto}", "usuario")

        # ── Siempre añadir el mensaje al historial ──
        self.messages.append({"role": "user", "content": texto})
        self.contexto_base.append({"role": "user", "content": texto})

        # ── INTERCEPCIONES DEL CÓDIGO (Fast Path vs Modelo) ──
        if texto.lower().startswith(("eliminar:", "quitar frase:")):
            self._intentar_edicion_directa(texto)
            return

        # Buscar TODOS los criterios mencionados después de una palabra de reevaluación
        if re.search(r'(?i)(?:reevalúa|corrige|revisa)', texto):
            cids_enc = list(dict.fromkeys(
                c for c in re.findall(r'C\d', texto.upper())
                if any(cr["id"] == c for cr in CRITERIOS_PROYECTO)
            ))
            if cids_enc:
                for cid in cids_enc:
                    self._lanzar_reevaluacion_quirurgica(cid, texto)
                return

        self._mostrar_progreso(True)
        self._set_status("Procesando respuesta del chat...")
        self.btn_enviar.configure(state="disabled")

        def worker():
            try:
                mensajes_llamada = list(self.messages)
                mensajes_llamada.append({
                    "role": "system",
                    "content": (
                        "REGLAS PARA ESTE TURNO DE CHAT:\n"
                        "1. NO uses frases como 'verdad absoluta' ni 'acepto como corrección definitiva'. Analiza con criterio propio.\n"
                        "2. DOBLE PENALIZACIÓN (CRÍTICA): Jamás descuentes puntos ni menciones un error en más de un criterio. ESTÁ ESTRICTAMENTE PROHIBIDO justificar una doble penalización diciendo que 'se evalúa desde otra perspectiva' (ej. visual, fenomenológica, matemática). Si un fallo ocurre (ej. discontinuidad), castígalo SOLO en un criterio y ELIMINA por completo el descuento en los demás, subiendo la nota en los criterios donde lo habías penalizado injustamente.\n"
                        "3. JUSTIFICACIÓN: Solo descuenta puntaje si hay carencia explícita o error técnico verificable.\n"
                        "4. Sé pedagógico, empático y directo. Si el usuario tiene razón, ACATA inmediatamente y elimina la penalización.\n"
                        "5. ¡CRÍTICO! Si en tu respuesta decides modificar la nota de algún criterio, DEBES incluir al final un bloque JSON con el formato exacto por cada criterio modificado:\n"
                        "```json\n{\"id\": \"C1\", \"puntaje\": 20, \"justificacion\": \"...\", \"razonamiento_interno\": \"...\"}\n```\n"
                        "De lo contrario, el sistema no actualizará los puntajes."
                    )
                })
                resp = self.llm.llamar(mensajes_llamada)
                self.after(0, lambda r=resp: self._post_mensaje(r))
            except Exception as e:
                self._log(f"✗ Error: {e}", "error")
                self._mostrar_progreso(False)
                self._set_status("❌ Error en el chat.")
                self.after(0, lambda: self.btn_enviar.configure(state="normal"))

        threading.Thread(target=worker, daemon=True).start()

    def _post_mensaje(self, respuesta: str):
        # 1. Analizar propuesta ANTES de imprimir en el chat
        BT = "``" + "`"
        bloques = re.findall(BT + r'json\s*(\{.*?\})\s*' + BT, respuesta, re.DOTALL)
        if not bloques: bloques = re.findall(r'\{.*?\}', respuesta, re.DOTALL)
        
        propuesta = None
        if bloques:
            try:
                data = _parsear_json_llm(bloques[0])
                if any(c["id"] == data.get("id") for c in self.resultados_criterios):
                    propuesta = data
            except: pass

        # 2. Imprimir en UI
        self.messages.append({"role": "assistant", "content": respuesta})
        self.contexto_base.append({"role": "assistant", "content": respuesta})
        self._mostrar_progreso(False)
        self._set_status("")
        self._log(f"\nModelo: {respuesta}", "modelo")
        self.btn_enviar.configure(state="normal")

        # 3. Lanzar ventana SI y SOLO SI hay propuesta válida
        if propuesta:
            self.propuesta_pendiente = propuesta
            precedentes = [h for h in self.historial_calibracion_evaluaciones if h["id"] == propuesta["id"]]
            info_hist = "\n".join([f"- {p['grupo']}: {p['puntaje']} pts" for p in precedentes]) or "Sin precedentes."
            self.after(0, lambda: self._mostrar_ventana_confirmacion(propuesta, info_hist))
    # ── Métodos de Código (Fast Paths importados de v8) ───────────────────

    def _intentar_edicion_directa(self, texto: str):
        """Edición de texto por código sin usar el LLM."""
        partes = re.split(r':', texto, maxsplit=1)
        if len(partes) < 2:
            self._log(" ⚠ Formato incorrecto. Usa: Eliminar: [texto a borrar]", "error")
            return
            
        frase_a_borrar = partes[1].strip()
        if len(frase_a_borrar) < 5:
            self._log(" ⚠ La frase a borrar es demasiado corta o ambigua.", "error")
            return
            
        encontrado = False
        for c in self.resultados_criterios:
            if frase_a_borrar.lower() in c.get("justificacion", "").lower() or frase_a_borrar.lower() in c.get("razonamiento_interno", "").lower():
                p = re.compile(re.escape(frase_a_borrar), re.IGNORECASE)
                c["justificacion"] = p.sub("", c.get("justificacion", "")).strip()
                c["razonamiento_interno"] = p.sub("", c.get("razonamiento_interno", "")).strip()
                self._log(f" ✏️ (Fast Path) Frase eliminada del criterio {c['id']} por código puro.", "sync")
                encontrado = True
        
        if not encontrado:
            self._log(f" ⚠ No se encontró la frase exacta en las justificaciones.", "aviso")
        self.btn_enviar.configure(state="normal")
        self.entry.focus()

    def _lanzar_reevaluacion_quirurgica(self, cid: str, instruccion: str):
        """Lanza una re-evaluación específica de un criterio aislando el contexto."""
        crit = next((c for c in CRITERIOS_PROYECTO if c["id"] == cid), None)
        if not crit:
            self._log(f" ⚠ El criterio {cid} no existe.", "error")
            return

        self._log(f" ⚡ (Fast Path) Iniciando reevaluación quirúrgica de {cid}...", "sistema")
        self._mostrar_progreso(True)
        self.btn_enviar.configure(state="disabled")

        BT = "``" + "`"
        enfoque_global = self.txt_enfoque_global.get("1.0", tk.END).strip()
        msgs = construir_prompt_criterio(crit, self.contexto_base, enfoque_global)
        último = msgs[-1]["content"]
        punto_insercion = último.find("Responde EXCLUSIVAMENTE")
        if punto_insercion == -1: punto_insercion = len(último)

        sec_pdf = self.parser.extraer_seccion_informe(self.archivos["informe"], crit["id"])
        sec_nb  = self.parser.extraer_celdas_ipynb_por_criterio(self.archivos["notebook_raw"], crit["id"])

        # Inyectar criterios ya evaluados (anti doble-penalización)
        evaluados_txt = ""
        if self.resultados_criterios:
            evaluados_txt = "\n=== CRITERIOS YA EVALUADOS EN ESTA SESIÓN (para evitar doble penalización) ===\n"
            for prev_res in self.resultados_criterios:
                if prev_res["id"] == crit["id"]:
                    continue
                evaluados_txt += (
                    f"- {prev_res['id']} ({prev_res['nombre']}): "
                    f"{prev_res['puntaje']}/{prev_res['maximo']} pts.\n"
                    f"  Justificación: {prev_res['justificacion']}\n"
                    f"  Razonamiento Interno: {prev_res['razonamiento_interno']}\n"
                )
            evaluados_txt += (
                "REGLA DE ORO INQUEBRANTABLE (EVITAR DOBLE PENALIZACIÓN): Si un error (ej. discontinuidad, falta de rango, error de código) ya justificó un descuento "
                "en CUALQUIER criterio anterior detallado arriba, ESTÁ TOTALMENTE PROHIBIDO volver a mencionarlo o descontar puntos por ese mismo error aquí. "
                "Ignora ese fallo para este criterio asumiendo que ya fue cobrado. NO uses excusas de 'perspectiva' o 'enfoque' para cobrarlo dos veces.\n\n"
            )

        # Inyectar calibración histórica
        calibracion_txt = ""
        historico_criterio = [h for h in self.historial_calibracion_evaluaciones if h["id"] == crit["id"]]
        if historico_criterio:
            calibracion_txt = "\n=== HISTORIAL DE CALIBRACIÓN PARA ESTE CRITERIO ===\n"
            calibracion_txt += "Utiliza los siguientes puntajes como referencia EXACTA de escala:\n"
            for h in historico_criterio:
                calibracion_txt += f"- {h['grupo']}: obtuvo {h['puntaje']} / {crit['maximo']} pts.\n  Contexto: {h['justificacion'][:200]}...\n"
            calibracion_txt += "AUDITORÍA OBLIGATORIA: Extrae una lista de todos los errores mencionados en los contextos de arriba (ej: ausencia de referencias cruzadas, formato de archivos, discontinuidad). Tienes que BUSCAR ACTIVAMENTE si este grupo en particular cometió esos mismos errores. Si los cometió, APLICA EL MISMO DESCUENTO. Es tu deber penalizar los mismos errores con la misma dureza.\n"
            calibracion_txt += "REGLAS DE CONSISTENCIA DE PUNTAJES:\n"
            calibracion_txt += "- El puntaje que asignes debe ser CONSISTENTE con grupos previos que tuvieron errores similares.\n"
            calibracion_txt += "- Si el puntaje difiere en más de 3 pts del promedio de los precedentes listados arriba, DEBES justificar la diferencia explícitamente en el campo 'razonamiento_interno'.\n"
            calibracion_txt += "- NO es aceptable asignar puntajes más altos sin una razón verificable en el código o informe.\n\n"

        contexto_slice = (
            f"\n=== EVIDENCIA RELEVANTE (extraída automáticamente) ===\n"
            f"[Segmento del informe PDF para este criterio]:\n{sec_pdf}\n\n"
            f"[Celdas del notebook asociadas a este criterio]:\n{sec_nb}\n\n"
            f"{calibracion_txt}"
            f"{evaluados_txt}"
            f"INSTRUCCIÓN DE CORRECCIÓN: El evaluador humano te ordenó lo siguiente en el chat: '{instruccion}'. ACATA esta instrucción y ajusta la nota y justificación en consecuencia.\n\n"
            f"IMPORTANTE — FORMATO DE LA RESPUESTA:\n"
            f"El campo 'justificacion' DEBE estar escrita como RETROALIMENTACIÓN FINAL para el estudiante, NO como descripción del proceso de corrección.\n"
            f"REGLAS:\n"
            f"1. Comienza SIEMPRE destacando algo positivo del trabajo en ese criterio (ej: 'El trabajo presenta una implementación sólida...', 'La simulación logra capturar adecuadamente...').\n"
            f"2. Si hay descuento, explícalo después con un 'Sin embargo, se descuenta puntaje porque...' o 'Se aplica un descuento debido a...'.\n"
            f"3. NUNCA uses frases como 'Se reevalúa', 'Se corrige', 'Se ajusta la nota', 'Se elimina la penalización' ni ninguna que describa el proceso de re-evaluación. El estudiante no debe saber que hubo una re-evaluación.\n"
            f"4. Si la corrección del profesor implica subir la nota y eliminar un descuento anterior, simplemente NO menciones el error eliminado y enfócate en lo positivo.\n\n"
        )
        nuevo_final = (
            f"INSTRUCCIONES ADICIONALES DE FORMATO:\n"
            f"1. Antes del bloque JSON, escribe un ANÁLISIS dirigido al profesor (no al estudiante) explicando tu razonamiento: "
            f"compara con las evaluaciones de otros grupos si hay calibración, justifica cualquier cambio de puntaje, "
            f"y señala qué aspectos del trabajo fundamentan tu decisión. Este análisis es interno y NO debe incluirse en la retroalimentación al estudiante.\n"
            f"2. Luego, al final de tu respuesta, incluye el bloque JSON con la reevaluación. "
            f"El campo 'justificacion' del JSON debe seguir las REGLAS 1-4 indicadas arriba (retroalimentación para el estudiante).\n"
            f"{BT}json\n"
            f"{{\n"
            f'  "id": "{crit["id"]}",\n'
            f'  "puntaje": <0-{crit["maximo"]}>,\n'
            f'  "justificacion": "Retroalimentación final para el estudiante...",\n'
            f'  "razonamiento_interno": "..."\n'
            f"}}\n"
            f"{BT}"
        )
        msgs[-1]["content"] = último[:punto_insercion] + contexto_slice + nuevo_final

        def worker():
            try:
                resp = self.llm.llamar(msgs)
                datos = _parsear_json_llm(resp)
                if isinstance(datos, dict) and "puntaje" in datos:
                    self.after(0, lambda r=resp, d=datos: self._aplicar_reevaluacion_quirurgica(cid, d, r))
                else:
                    self.after(0, lambda: self._log(f" ⚠ Error: formato JSON inválido al reevaluar {cid}.", "error"))
            except Exception as e:
                self.after(0, lambda: self._log(f" ✗ Error de conexión reevaluando {cid}: {e}", "error"))
            finally:
                self.after(0, lambda: self._mostrar_progreso(False))
                self.after(0, lambda: self.btn_enviar.configure(state="normal"))

        threading.Thread(target=worker, daemon=True).start()

    @staticmethod
    def _sanitizar_justificacion(justificacion: str, maximo: float, puntaje: float) -> str:
        """Corrige justificaciones que describen el proceso de re-evaluación en vez de dar retroalimentación final."""
        if not justificacion:
            return justificacion
        texto = justificacion.strip()
        if re.match(
            r'(?i)^se\s+(reeval(ú|u)a|corrige|elimina|ajusta|modifica|'
            r'ha\s+(reeval|correg|elimin|ajust|modific)|penaliza|descuenta|'
            r'aplica\s+un\s+descuento)',
            texto
        ):
            intro = "El trabajo presenta avances significativos en este criterio. "
            if puntaje < maximo:
                intro += "Sin embargo, "
            return intro + texto[0].lower() + texto[1:]
        return justificacion

    def _programar_impresion_reporte(self):
        """Cancela programaciones anteriores e imprime el reporte consolidado tras un retraso."""
        if self._reporte_pendiente_id is not None:
            self.after_cancel(self._reporte_pendiente_id)
        self._reporte_pendiente_id = self.after(800, self._imprimir_reporte_consolidado)

    def _imprimir_reporte_consolidado(self):
        """Imprime el reporte estructurado de forma única y limpia en la interfaz."""
        self._reporte_pendiente_id = None
        self._log(f"\n{'='*60}\n{self._construir_texto_reporte()}\n{'='*60}", "modelo")

    def _aplicar_reevaluacion_quirurgica(self, cid: str, datos: dict, respuesta_cruda: str = ""):
        # Mostrar respuesta del modelo en el chat (sin el reporte completo masivo aún)
        if respuesta_cruda:
            self._log(f"\nModelo: {respuesta_cruda}", "modelo")
            self.messages.append({"role": "assistant", "content": respuesta_cruda})
            self.contexto_base.append({"role": "assistant", "content": respuesta_cruda})

        for c in self.resultados_criterios:
            if c["id"] == cid:
                viejo_pts = c["puntaje"]
                c["puntaje"] = min(float(datos.get("puntaje", 0)), float(c["maximo"]))
                just_raw = datos.get("justificacion", "")
                c["justificacion"] = self._sanitizar_justificacion(just_raw, float(c["maximo"]), c["puntaje"])
                c["razonamiento_interno"] = datos.get("razonamiento_interno", "")
                
                flecha = "↗" if c["puntaje"] > viejo_pts else "↘" if c["puntaje"] < viejo_pts else "="
                self._log(f" ✅ {cid} Reevaluado quirúrgicamente: {viejo_pts} → {c['puntaje']} pts {flecha}", "sync")
                self._recalcular_puntajes()
                self._actualizar_indice_auditoria(c)
                break

        # Programar la impresión diferida para evitar múltiples reportes duplicados si hay reevaluaciones paralelas
        self._programar_impresion_reporte()

    # ── MÉTODO CORREGIDO: Construcción de Reporte Consistente ──────────────────

    def _construir_texto_reporte(self) -> str:
        total, nota = self._recalcular_puntajes(silencio=True)
        
        ests_oficiales = getattr(self, "info_grupo", {}).get("estudiantes", [])
        integrantes_str = ", ".join(
            f"{e['nombre']} {e['apellido']}{' (' + e['rol'] + ')' if e.get('rol') else ''}"
            for e in ests_oficiales
        ) if ests_oficiales else self.nombres_estudiantes

        reporte = [
            "[EVALUACIÓN – FIS3149 – Proyecto 2 Mecánica Cuántica]",
            f"Integrantes: {integrantes_str}",
            ""
        ]
        
        for c in self.resultados_criterios:
            reporte.append(f"{c['id']} {c['nombre'][:35]:<35} {c['puntaje']:>4.1f} / {c['maximo']}")

        reporte.extend([
            "-" * 50,
            f"TOTAL ACUMULADO: {total:.1f} / 100",
            f"NOTA FINAL: {nota:.1f} / 7.0",
            "",
            "=== RETROALIMENTACIÓN PARA LOS ESTUDIANTES ==="
        ])
        
        for c in self.resultados_criterios:
            reporte.append(f"• {c['id']}: {c.get('justificacion', '')}")

        reporte.extend([
            "", "=== COMENTARIO FINAL ===",
            self.comentario_final,
            "", "=== OBSERVACIONES INTERNAS PARA EL PROFESOR ===",
            f"Fecha de Evaluación: {datetime.now().strftime('%d-%m-%Y %H:%M:%S')}"
        ])
        
        for c in self.resultados_criterios:
            reporte.append(f"• {c['id']} (Razonamiento): {c.get('razonamiento_interno', '')}")

        reporte.extend([
            "", "=== DECLARACIONES DE ROLES E INTELIGENCIA ARTIFICIAL ===",
            f"Uso declarado de IA: {self.info_contribuciones.get('declaracion_ia', 'No provisto')}",
            f"Roles y horas de trabajo:\n{self.info_contribuciones.get('roles_horas', 'No provisto')}"
        ])

        return "\n".join(reporte)

    # ── MÉTODO CORREGIDO: Generación de Reporte Forzada ───────────────────────

    def _generar_reporte(self):
        grupo_ui = self.grupo_nombre_entry.get().strip() or "grupo_evaluado"
        txt_filename = f"evaluacion_{grupo_ui}.txt"
        
        # Seguridad 1: Validación de Sobreescritura
        if os.path.exists(txt_filename):
            if not messagebox.askyesno("Archivo existente", 
                f"El archivo '{txt_filename}' ya existe.\n¿Deseas SOBREESCRIBIRLO?"):
                self._log(" ℹ️ Escritura cancelada por seguridad.", "aviso")
                return

        # Seguridad 2: Validación cruzada de ID
        if self.info_grupo.get("id_registrado") and self.info_grupo["id_registrado"] != grupo_ui:
             if not messagebox.askyesno("Advertencia de ID", 
                f"El nombre '{grupo_ui}' no coincide con el ID registrado al cargar la nómina ({self.info_grupo['id_registrado']}).\n¿Continuar de todas formas?"):
                return

        # Bloquear botón para evitar escrituras en cola
        self.btn_generar_reporte.configure(state="disabled")
        
        # Disparar flujo de pulido y enlazar el guardado físico al terminar
        self._corregir_ortografia_reporte_completo(callback=self._guardar_reporte_fisico)

    def _guardar_reporte_fisico(self):
        grupo_ui = self.grupo_nombre_entry.get().strip() or "grupo_evaluado"
        txt_filename = f"evaluacion_{grupo_ui}.txt"
        json_filename = f"estado_{grupo_ui}.json"
        
        self._recalcular_puntajes(silencio=True)
        
        # Utilizar la versión pulida si existe; de lo contrario construir la por defecto
        texto_final = self._texto_reporte_corregido if self._texto_reporte_corregido else self._construir_texto_reporte()
        
        try:
            with open(txt_filename, 'w', encoding='utf-8') as f:
                f.write(texto_final)
            
            _, nota = self._recalcular_puntajes(silencio=True)
            
            # Guardamos los estudiantes oficiales seleccionados en memoria (con RUT y metadatos)
            # dentro del JSON del grupo individual para futuros cruces exactos.
            estado_data = {
                "grupo": grupo_ui, 
                "integrantes": self.nombres_estudiantes,
                "estudiantes": self.info_grupo.get("estudiantes", []), # Lista detallada de la nómina
                "total": sum(c["puntaje"] for c in self.resultados_criterios),
                "nota": nota, 
                "criterios": self.resultados_criterios
            }
            with open(json_filename, 'w', encoding='utf-8') as f:
                json.dump(estado_data, f, ensure_ascii=False, indent=2)

            self._log(f"\n✅ REPORTE ACTUALIZADO Y GUARDADO: {txt_filename}", "sistema")
            
            # Actualizar (u originar en frío) la auditoría maestra de precedentes
            self._actualizar_auditoria_maestra_con_grupo(grupo_ui, self.resultados_criterios)
            
            messagebox.showinfo("Reporte Exportado", f"Archivos del {grupo_ui} actualizados correctamente.")
        except Exception as e:
            self._log(f"✗ Error crítico escribiendo archivos: {e}", "error")
            messagebox.showerror("Error", f"No se pudo guardar el reporte: {e}")
        finally:
            # Restaurar el botón a su estado normal
            self.btn_generar_reporte.configure(state="normal")
            # Vaciar el búfer temporal para la siguiente evaluación
            self._texto_reporte_corregido = None

    def _actualizar_auditoria_maestra_con_grupo(self, grupo_ui, criterios_evaluados):
        """Actualiza la base de datos de auditoría con las falencias detectadas en este grupo."""
        idx_path = Path("auditoria_maestra.json")
        data = {}
        
        # Cold Start: Si existe, cargamos. Si no existe, data queda como dict vacío.
        if idx_path.exists():
            try:
                data = json.loads(idx_path.read_text(encoding="utf-8"))
            except Exception as e:
                self._log(f"⚠ Error cargando auditoría previa para actualización: {e}", "error")
                data = {}

        actualizados = 0
        for c in criterios_evaluados:
            razonamiento = c.get("razonamiento_interno", "")
            tag = self._extraer_tag_falencia(razonamiento)
            if not tag:
                continue
                
            cid = c.get("id", "C?")
            if cid not in data:
                data[cid] = {}
            if tag not in data[cid]:
                data[cid][tag] = []
            
            # Idempotencia: Evitar duplicados si el profesor sobrescribe el mismo grupo
            data[cid][tag] = [entry for entry in data[cid][tag] if entry.get("grupo") != grupo_ui]
            
            data[cid][tag].append({
                "grupo": grupo_ui,
                "puntaje": c.get("puntaje", 0),
                "justificacion": c.get("justificacion", "")[:200]
            })
            actualizados += 1

        if actualizados > 0:
            try:
                idx_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
                self.indice_auditoria = data
                self._log("✓ Base de datos 'auditoria_maestra.json' actualizada con éxito.", "sistema")
            except Exception as e:
                self._log(f"⚠ Error escribiendo actualización en auditoría maestra: {e}", "error")

    def _mostrar_ventana_confirmacion(self, datos, historial):
        self._log(f"\n{'='*20} AUDITORÍA PARA {datos['id']} {'='*20}", "sync")
        self._log(f"Propuesta: {datos['puntaje']} pts", "sync")
        self._log(f"Precedentes encontrados:\n{historial}", "sync")
        self._log(f"{'='*56}", "sync")
        
        msg = f"¿Apruebas la corrección del criterio {datos['id']} con puntaje {datos['puntaje']}?"
        
        if messagebox.askyesno("Confirmar Corrección", msg):
            self._aplicar_reevaluacion_quirurgica(datos['id'], datos)
            self.propuesta_pendiente = None
            
            if hasattr(self, 'cola_reevaluaciones') and self.cola_reevaluaciones:
                self.cola_reevaluaciones.pop(0)
                if self.cola_reevaluaciones:
                    self._procesar_siguiente_en_cola()
        else:
            self._log(f" ℹ️ Corrección rechazada para {datos['id']}. Interacción sigue en el chat.", "aviso")

    def _generar_acta_consolidada(self):
        """Genera la planilla de notas final cruzando la nómina oficial (CSV) con las evaluaciones JSON."""
        ruta_csv = self.ruta_csv_nomina
        if not ruta_csv or not Path(ruta_csv).exists():
            messagebox.showerror(
                "Falta Nómina Oficial", 
                "No se ha configurado la nómina oficial del curso (archivo CSV).\n"
                "Por favor, cárguela primero usando el botón '👥 Configurar Grupo / Nómina'."
            )
            return

        self._log("\n── GENERANDO ACTA CONSOLIDADA BASADA EN NÓMINA OFICIAL ──", "sistema")
        self._mostrar_progreso(True)
        self._set_status("Consolidando acta...")

        # 1. Escanear y cargar todos los estado_grupo_*.json en el directorio actual
        evaluaciones = []
        ruta_base = Path(ruta_csv).parent if ruta_csv else Path(".")
        archivos_json = list(ruta_base.glob("estado_grupo_*.json"))
        
        for f in archivos_json:
            try:
                data = json.loads(f.read_text(encoding="utf-8-sig"))
                evaluaciones.append(data)
            except Exception as e:
                self._log(f"⚠ Error leyendo archivo de estado {f.name}: {e}", "aviso")

        if not evaluaciones:
            self._log("⚠ No se encontraron archivos de evaluación (estado_grupo_*.json) para consolidar.", "aviso")
            self._mostrar_progreso(False)
            return

        # Funciones auxiliares de correspondencia difusa (Fuzzy Match)
        def normalizar_texto(texto):
            if not texto: 
                return ""
            # Remover acentos, decodificar unicode y convertir a minúsculas
            texto_norm = unidecode.unidecode(texto).lower()
            # Extraer solo palabras alfanuméricas
            return re.findall(r'\b\w+\b', texto_norm)

        def coincide_fuzzy(estudiante_csv, integrantes_str):
            # Obtener las palabras normalizadas del string de integrantes
            int_words = normalizar_texto(integrantes_str)
            if not int_words: 
                return False
                
            # Normalizar nombre y primer apellido de la nómina
            first_name_words = normalizar_texto(estudiante_csv.get("nombres", ""))
            last_name_words = normalizar_texto(estudiante_csv.get("apellido1", ""))
            
            # El emparejamiento es positivo si al menos una palabra del primer nombre 
            # y el primer apellido de la nómina coinciden en la lista de integrantes del JSON.
            tiene_nombre = any(w in int_words for w in first_name_words)
            tiene_apellido = any(w in int_words for w in last_name_words)
            return tiene_nombre and tiene_apellido

        # 2. Cargar la nómina oficial del CSV con detección robusta de codificación
        estudiantes_csv = []
        try:
            # Leer los primeros 1024 bytes en crudo para detectar codificación de forma infalible (BOM / Null bytes)
            with open(ruta_csv, "rb") as f_raw:
                raw_bytes = f_raw.read(1024)
            
            # Detectar marcas de orden de bytes (BOM) o presencia de bytes nulos característicos de UTF-16
            if raw_bytes.startswith(b"\xff\xfe") or raw_bytes.startswith(b"\xfe\xff"):
                encoding_usado = "utf-16"
            elif raw_bytes.startswith(b"\xef\xbb\xbf"):
                encoding_usado = "utf-8-sig"
            elif b"\x00" in raw_bytes:
                encoding_usado = "utf-16"
            else:
                try:
                    raw_bytes.decode("utf-8")
                    encoding_usado = "utf-8"
                except UnicodeDecodeError:
                    encoding_usado = "latin-1"

            with open(ruta_csv, encoding=encoding_usado) as f:
                # Sanitizar cabecera removiendo BOMs residuales o caracteres nulos invisibles
                cabecera_linea = f.readline().replace('\ufeff', '').replace('\x00', '').strip()
                delim = ";" if ";" in cabecera_linea else ","
                cabeceras = [col.strip().lower() for col in cabecera_linea.split(delim) if col.strip()]
                
                idx_rut = None
                idx_nombres = None
                idx_ap1 = None
                idx_ap2 = None
                
                # Mapeo de cabeceras dinámica (soporta 'Rut' o 'Rol')
                for idx_c, cab in enumerate(cabeceras):
                    cab_clean = "".join(c for c in cab if c.isalnum() or c.isspace()).strip()
                    
                    if ('rut' in cab_clean or 'rol' in cab_clean or 'id' in cab_clean or 'run' in cab_clean) and 'apellido' not in cab_clean:
                        idx_rut = idx_c
                    elif cab_clean == 'nombres' or 'nombre' in cab_clean:
                        idx_nombres = idx_c
                    elif 'primer' in cab_clean and 'apellido' in cab_clean:
                        idx_ap1 = idx_c
                    elif 'segundo' in cab_clean and 'apellido' in cab_clean:
                        idx_ap2 = idx_c
                    elif 'apellido' in cab_clean and idx_ap1 is None:
                        idx_ap1 = idx_c

                # FALLBACKS POSICIONALES DE EMERGENCIA (si el mapeo falla)
                if idx_rut is None and len(cabeceras) > 0:
                    idx_rut = 0
                if idx_nombres is None and len(cabeceras) > 1:
                    idx_nombres = 1
                if idx_ap1 is None and len(cabeceras) > 2:
                    idx_ap1 = 2
                if idx_ap2 is None and len(cabeceras) > 3:
                    idx_ap2 = 3

                # Diagnóstico visible en la consola de chat
                self._log(f"🔍 Diagnóstico Cabeceras: Encontradas {len(cabeceras)} columnas usando encoding '{encoding_usado}' y separador '{delim}'", "sistema")
                self._log(f"   ↳ Cabeceras leídas: {cabeceras}", "sistema")
                self._log(f"   ↳ Índices asignados: Rut={idx_rut}, Nombres={idx_nombres}, Primer Apellido={idx_ap1}, Segundo Apellido={idx_ap2}", "sistema")

                if idx_rut is None or idx_nombres is None or idx_ap1 is None:
                    self._log("✗ Error: No se pudieron asignar las columnas mínimas (Rut, Nombres, Primer Apellido).", "error")
                    self._mostrar_progreso(False)
                    return

                f.seek(0)
                lector = csv.reader(f, delimiter=delim)
                next(lector) # Saltar cabecera original
                
                for fila in lector:
                    if len(fila) <= max(idx_rut, idx_nombres, idx_ap1):
                        continue
                    rut = fila[idx_rut].strip()
                    nombres = fila[idx_nombres].strip()
                    ap1 = fila[idx_ap1].strip()
                    ap2 = fila[idx_ap2].strip() if (idx_ap2 is not None and idx_ap2 < len(fila)) else ""
                    
                    if not rut or not nombres:
                        continue
                    
                    estudiantes_csv.append({
                        "rut": rut,
                        "nombres": nombres,
                        "apellido1": ap1,
                        "apellido2": ap2
                    })
        except Exception as e:
            self._log(f"✗ Error leyendo la nómina original: {e}", "error")
            self._mostrar_progreso(False)
            return

        # 3. Cruzar Nómina CSV contra Evaluaciones JSON (Híbrido exacto + difuso)
        acta_rows = []
        for est in estudiantes_csv:
            eval_encontrada = None
            
            for ev in evaluaciones:
                # Caso A: Búsqueda exacta por RUT (en grupos nuevos con llave "estudiantes")
                est_lista_json = ev.get("estudiantes", [])
                for ej in est_lista_json:
                    rol_json = ej.get("rol", ej.get("rut", "")).strip()
                    if rol_json and rol_json == est["rut"]:
                        eval_encontrada = ev
                        break
                if eval_encontrada: 
                    break
                
                # Caso B: Coincidencia difusa de nombres (para rescatar los 18 grupos históricos)
                integrantes_str = ev.get("integrantes", "")
                if integrantes_str and coincide_fuzzy(est, integrantes_str):
                    eval_encontrada = ev
                    break
            
            # Rellenar datos de notas si se encuentra la evaluación
            if eval_encontrada:
                grupo_id = eval_encontrada.get("grupo", "desconocido")
                nota_final = eval_encontrada.get("nota", eval_encontrada.get("total", 0.0))
                
                # Re-cálculo de nota si el JSON histórico solo tiene puntaje total
                if "nota" not in eval_encontrada and "total" in eval_encontrada:
                    nota_final = round((float(eval_encontrada["total"]) * 6.0 / 100.0) + 1.0, 1)
                
                # Desglose de los criterios C1-C5
                c_dict = {c["id"]: c["puntaje"] for c in eval_encontrada.get("criterios", []) if "id" in c}
                c1 = c_dict.get("C1", "")
                c2 = c_dict.get("C2", "")
                c3 = c_dict.get("C3", "")
                c4 = c_dict.get("C4", "")
                c5 = c_dict.get("C5", "")
            else:
                grupo_id = ""
                nota_final = ""
                c1 = c2 = c3 = c4 = c5 = ""

            # Armar la fila preservando la estructura de identidad
            acta_rows.append([
                est["rut"],
                est["nombres"],
                est["apellido1"],
                est["apellido2"],
                grupo_id,
                str(nota_final).replace(".", ","), # Coma decimal para Excel local en español
                str(c1).replace(".", ","),
                str(c2).replace(".", ","),
                str(c3).replace(".", ","),
                str(c4).replace(".", ","),
                str(c5).replace(".", ",")
            ])

        # 4. Exportar el CSV del Acta Consolidada
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        acta_path = Path.cwd() / f"acta_consolidada_proyectos_{ts}.csv"
        
        headers = ["Rut", "Nombres", "Primer Apellido", "Segundo Apellido", "Grupo", "Nota Final", "C1", "C2", "C3", "C4", "C5"]
        try:
            with open(acta_path, "w", encoding="utf-8", newline="") as f:
                writer = csv.writer(f, delimiter=";")
                writer.writerow(headers)
                writer.writerows(acta_rows)
            
            self._log(f"✓ Acta de calificaciones consolidada con éxito: {acta_path.name}", "sistema")
            messagebox.showinfo("Acta Generada", f"Se generó la planilla cruzada por RUTs con éxito:\n\n{acta_path.name}")
        except Exception as e:
            self._log(f"✗ Error escribiendo acta unificada: {e}", "error")
            messagebox.showerror("Error", f"No se pudo guardar la planilla: {e}")
        finally:
            self._mostrar_progreso(False)
            self._set_status("")

    def _nueva_evaluacion(self):
        if self.messages:
            if not messagebox.askyesno("Nueva Evaluación", "¿Deseas iniciar una nueva evaluación?\nSe descartará el historial de la sesión activa."):
                return

        # Limpiar histórico de mensajes, celdas y resultados de evaluación específicos
        self.messages = []
        self.contexto_base = []
        self.archivos = {}
        self.sesion_activa = False
        self.resultados_criterios = []
        self.cancelar_evaluacion = False
        self.cancelar_todo = False
        self._texto_reporte_corregido = None

        # Comentario final por defecto
        self.comentario_final = "¡Buen trabajo! Este informe demuestra esfuerzo y dedicación. Tomen estas observaciones como oportunidades para seguir puliendo sus habilidades analíticas y computacionales. ¡Sigan así!"
        
        # Limpiar rutas de archivos del grupo anterior
        self.ruta_notebook.set("")
        self.ruta_informe.set("")
        self.ruta_contribuciones.set("")
        
        # NOTA CLAVE: Conservar la lista de JSONs de calibración de estados previos (self.rutas_estado_prev)
        # y la base de datos de estudiantes en el widget de la UI para no obligar al docente a cargarlos de nuevo.

        self.chat_area.configure(state="normal")
        self.chat_area.delete("1.0", "end")
        self.chat_area.configure(state="disabled")
        
        self.btn_verificar.configure(state="normal")
        self.btn_evaluar.configure(text="⚡ EVALUAR CRITERIOS", bg="#059669", command=self._iniciar_evaluacion, state="disabled")
        self.btn_detener.configure(state="disabled")
        self.btn_generar_reporte.configure(state="disabled")
        self.btn_enviar.configure(state="disabled")
        
        self._set_status("")
        self._log("── SISTEMA REINICIADO — LISTO PARA EVALUAR OTRO GRUPO ──", "sistema")
        self._log("📊 (Se conservan los JSON de calibración histórica cargados en la sesión)", "sistema")


# ══════════════════════════════════════════════════════════════════════════════
# 10. INICIO DEL SCRIPT
# ══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    wizard = WizardConfig()
    wizard.mainloop()

    if wizard.result is None:
        sys.exit(0)

    llm_service = LLMService(config=wizard.result)
    app = EvaluadorApp(llm_service=llm_service, parser=DocumentParser)
    app.mainloop()
