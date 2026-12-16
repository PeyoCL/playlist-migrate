# Política de Seguridad

`playlist-migrate` se toma muy en serio la seguridad y privacidad de las credenciales de los usuarios (como claves de API de Spotify, tokens OAuth y cabeceras de sesión de YouTube Music).

---

## 🛡️ Versiones Soportadas

Solo la última versión publicada y la rama `main` reciben actualizaciones de seguridad.

| Versión        | Python   | Soportada          |
| -------------- | -------- | ------------------ |
| `0.4.x` / `main` | 3.15+    | :white_check_mark: |
| `< 0.4`        | 3.14     | :x:                |

---

## 🚨 Reportar una Vulnerabilidad

Si descubres una vulnerabilidad de seguridad en este proyecto, por favor **no abras un issue público en GitHub**.

### Método 1: Reporte Privado de Vulnerabilidades en GitHub (Recomendado)
Usa la función [Private Vulnerability Reporting](https://github.com/PeyoCL/playlist-migrate/security/advisories/new) de GitHub:
1. Ve a la pestaña **Security** de este repositorio.
2. Haz clic en **Advisories** -> **Report a vulnerability**.
3. Incluye los detalles, pasos para reproducirla e impacto potencial.

### Método 2: Contacto Directo
También puedes contactar directamente al mantenedor a través de GitHub [@PeyoCL](https://github.com/PeyoCL).

---

## 🔒 Buenas Prácticas de Seguridad para Usuarios

- **Nunca subas `.env` ni `headers_auth.json`**: Estos archivos contienen tokens y cookies sensibles. Están ignorados por defecto en `.gitignore`.
- **Hooks pre-commit**: Este repositorio utiliza análisis estático de seguridad automatizado (**Bandit**), escaneo de vulnerabilidades en dependencias (**pip-audit**) y detección de claves privadas/secretos en pre-commit y CI.
