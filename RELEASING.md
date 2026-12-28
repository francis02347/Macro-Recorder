# Publicar y actualizar Macro Recorder Studio

## Configuración inicial

1. Crea un repositorio **público** en GitHub para el código y sube el proyecto.
   La comprobación de versiones usa la API pública de GitHub; los repositorios
   privados requieren autenticación adicional.
2. Verifica en `core/app_info.py` que `GITHUB_OWNER` y `GITHUB_REPO` coincidan
   con la URL del repositorio. Ahora están configurados como
   `francis02347/Macro-Recorder`.
3. Revisa los archivos `.mrec.json` y `.mrf` antes de publicar el código. Git
   los ignora porque pueden contener macros con datos personales o del negocio.
   Si alguno es una macro de demostración que sí debe distribuirse, publícala
   conscientemente como recurso separado.

## Publicar una versión

1. Cambia `APP_VERSION` en `core/app_info.py` (por ejemplo, a `0.1.2` para la siguiente versión).
2. Confirma y sube los cambios al repositorio.
3. Crea y sube una etiqueta que coincida exactamente, con prefijo `v`:

   ```powershell
   git tag v0.1.1
   git push origin v0.1.1
   ```

4. GitHub Actions ejecutará las pruebas, empaquetará la aplicación para Windows
   y publicará `MacroRecorderStudio-Setup-0.1.1.exe` en GitHub Releases.
5. Las instalaciones existentes buscarán versiones nuevas al iniciar (en segundo
   plano) y también tendrán **Help → Check for Updates**. La aplicación abre la
   página de la versión para que el usuario descargue y ejecute el instalador.

El instalador instala el programa por usuario y no modifica macros ni archivos
de configuración. No publiques datos de macros junto con el código sin revisar
su contenido.
