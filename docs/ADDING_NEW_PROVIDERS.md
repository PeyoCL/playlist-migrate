# Añadir un Nuevo Proveedor de Música

`playlist-migrate` fue diseñado desde el principio para ser extensible. Gracias al protocolo `MusicProvider`, puedes añadir soporte para cualquier servicio de streaming implementando una sola clase, sin modificar el core del migrador.

---

## Visión General

El flujo de integración de un nuevo proveedor tiene 4 pasos:

```
1. Implementar MusicProvider  →  2. Registrar en CLI  →  3. Añadir Tests  →  4. Documentar
```

---

## 1. Implementar el Protocolo `MusicProvider`

El contrato que debe cumplir cualquier cliente está definido en [`playlist_migrate/interfaces.py`](../playlist_migrate/interfaces.py). Gracias a `typing.Protocol`, **no necesitas heredar** de ninguna clase base: solo debes implementar los métodos con las firmas y tipos esperados (duck typing estructural).

> [!TIP]
> En `playlist_migrate/interfaces.py`, la definición del protocolo utiliza directamente los *docstrings* como cuerpo de cada método, cumpliendo con los estándares de análisis estático de **CodeQL** y **Ruff** (evitando sentencias `...` redundantes).

Crea un nuevo archivo en `playlist_migrate/providers/`:

```python
# playlist_migrate/providers/your_service.py
from __future__ import annotations

from playlist_migrate.models import Playlist, Track
from playlist_migrate.utils import with_retries


class YourServiceClient:
    """Client for YourService implementing the MusicProvider protocol."""

    def __init__(self, api_key: str) -> None:
        # Inicializa tu cliente con las credenciales necesarias
        self._api_key = api_key

    def get_playlist(self, identifier: str) -> Playlist:
        """Obtiene una playlist completa (con todos sus tracks) del servicio.

        Args:
            identifier: ID nativo o URL de la playlist en el servicio.

        Returns:
            Playlist con todos sus tracks como objetos Track.
        """
        # Implementación: llamada a la API y mapeo a modelo Track/Playlist
        ...

    def get_existing_playlist(self, name: str) -> Playlist | None:
        """Busca una playlist por nombre exacto en la biblioteca del usuario.

        Returns:
            La Playlist si se encuentra, None en caso contrario.
        """
        # Implementación: búsqueda de playlist existente
        ...

    def search_track(self, track: Track) -> str | None:
        """Busca un track en el servicio y devuelve su ID nativo (o URI).

        Prioriza la búsqueda por ISRC si el servicio lo soporta,
        ya que ofrece un matching exacto y sin ambigüedades.

        Returns:
            El ID nativo del track en el servicio, o None si no se encontró.
        """
        # Implementación: búsqueda por ISRC o título/artistas con score_candidate
        ...

    def create_playlist(self, title: str, description: str = "") -> str:
        """Crea una nueva playlist vacía y devuelve su ID nativo."""
        # Implementación: creación en la API
        ...

    def add_tracks(
        self,
        playlist_id: str,
        track_ids: list[str],
        chunk_size: int = 100,
    ) -> None:
        """Añade tracks a una playlist existente en lotes seguros.

        Args:
            playlist_id: ID nativo de la playlist destino.
            track_ids: Lista de IDs o URIs nativos a añadir.
            chunk_size: Tamaño de lote según límites de la API del servicio.
        """
        # Implementación: iteración por chunks y envío a la API
        ...

    def clear_playlist(self, playlist_id: str) -> None:
        """Elimina todos los tracks de una playlist (usado en modo --sync)."""
        # Implementación: vaciar playlist
        ...

    def get_liked_songs(self) -> Playlist:
        """Obtiene la biblioteca de canciones favoritas / 'me gusta' del usuario autenticado."""
        # Implementación: obtener favoritos del usuario
        ...

    def add_liked_songs(
        self,
        track_ids: list[str],
        chunk_size: int = 50,
    ) -> None:
        """Marca o guarda canciones en la biblioteca de favoritos del usuario autenticado."""
        # Implementación: guardar canciones favoritas
        ...
```

Exporta el nuevo cliente en [`playlist_migrate/providers/__init__.py`](../playlist_migrate/providers/__init__.py).

### Definición del Protocolo en `interfaces.py`

Para referencia, el contrato base en [`playlist_migrate/interfaces.py`](../playlist_migrate/interfaces.py) se define de la siguiente manera:

```python
class MusicProvider(Protocol):
    def get_playlist(self, identifier: str) -> Playlist:
        """Fetch a full playlist including all tracks."""

    def get_existing_playlist(self, name: str) -> Playlist | None:
        """Find and return a user playlist with the given name, or None."""

    def search_track(self, track: Track) -> str | None:
        """Search the service for a track and return its native ID (or URI)."""

    def create_playlist(self, title: str, description: str = "") -> str:
        """Create a new playlist for the authenticated user."""

    def add_tracks(self, playlist_id: str, track_ids: list[str], chunk_size: int) -> None:
        """Add a list of native track IDs to the specified playlist."""

    def clear_playlist(self, playlist_id: str) -> None:
        """Remove all tracks from the specified playlist."""

    def get_liked_songs(self) -> Playlist:
        """Fetch the authenticated user's liked / favorite songs library."""

    def add_liked_songs(self, track_ids: list[str]) -> None:
        """Add / mark tracks as liked in the authenticated user's native library."""
```

### Modelos Compartidos

Usa siempre los modelos de [`playlist_migrate/models.py`](../playlist_migrate/models.py):

| Modelo | Campos clave |
|---|---|
| `Track` | `title`, `artists`, `album`, `duration_ms`, `isrc`, `video_id`, `spotify_id` |
| `Playlist` | `id`, `name`, `description`, `source`, `tracks`, `cover_url` |

El campo `source` de `Playlist` debe ser el nombre legible del servicio (ej: `"My Service"`).

### Manejo de Errores

Usa las excepciones de [`playlist_migrate/exceptions.py`](../playlist_migrate/exceptions.py) para que el migrador pueda hacer retry automático:

```python
from playlist_migrate.exceptions import NetworkError, RateLimitError

# En tus métodos:
if response.status_code == 429:
    raise RateLimitError("MyService rate limit reached")
if response.status_code >= 500:
    raise NetworkError(f"MyService server error: {response.status_code}")
```

Decora los métodos que hacen llamadas externas con `@with_retries`:

```python
from playlist_migrate.utils import with_retries

@with_retries(max_retries=3, base_delay=1.0)
def search_track(self, track: Track) -> str | None:
    ...
```

---

## 2. Registrar el Proveedor en la CLI

Edita [`playlist_migrate/cli.py`](../playlist_migrate/cli.py) para registrar las opciones y la instanciación del nuevo proveedor:

### 2a. Añadir al argumento `choices`

```python
# En _add_migration_arguments(), busca los argumentos --source y --target
p.add_argument(
    "--source",
    "-s",
    choices=["spotify", "ytmusic", "myservice"],  # ← añade aquí
    help="Source platform identifier.",
)
p.add_argument(
    "--target",
    "-t",
    choices=["spotify", "ytmusic", "myservice"],  # ← y aquí
    help="Target platform identifier.",
)
```

### 2b. Instanciar el cliente

```python
# En _init_providers():
if "myservice" in platforms:
    from playlist_migrate.providers.your_service import YourServiceClient

    providers["myservice"] = YourServiceClient(api_key=os.getenv("MY_SERVICE_API_KEY"))
```

Con esto, el comando ya es funcional directamente:

```bash
playlist-migrate "PLAYLIST_ID" --source myservice --target spotify
```

---

## 3. Añadir Tests

### 3a. Fixture en `tests/conftest.py`

```python
@pytest.fixture
def mock_myservice() -> MagicMock:
    """Mocked YourServiceClient fixture."""
    mock = MagicMock()
    mock.get_existing_playlist.return_value = None
    mock.create_playlist.return_value = "ms_playlist_001"
    return mock
```

### 3b. Tests en `tests/test_migrator.py`

```python
class TestMigratorMyServiceToSpotify:
    def _make_migrator(self, mock_ms, mock_sp):
        return PlaylistMigrator(providers={"myservice": mock_ms, "spotify": mock_sp})

    @pytest.mark.asyncio
    async def test_new_playlist_created(self, mock_ms, mock_sp):
        tracks = [make_track("Song A"), make_track("Song B")]
        source_pl = make_playlist(name="My PL", tracks=tracks, source="My Service")

        mock_ms.get_playlist.return_value = source_pl
        mock_sp.search_track.side_effect = ["spotify:track:aaa", "spotify:track:bbb"]
        mock_sp.get_existing_playlist.return_value = None
        mock_sp.create_playlist.return_value = "sp_new"

        migrator = self._make_migrator(mock_ms, mock_sp)
        result = await migrator.migrate(
            source_id="myservice", target_id="spotify", playlist_identifier="ms_pl_001"
        )

        assert result.migrated_count == 2
        assert result.target_playlist_id == "sp_new"
```

Asegúrate de cubrir:
- ✅ Nueva playlist creada desde cero
- ✅ Playlist existente con detección de duplicados
- ✅ Playlist vacía en el origen
- ✅ Tracks no encontrados en el destino
- ✅ Manejo de `RateLimitError` y `NetworkError`

---

## 4. Documentar el Proveedor

Crea un archivo `docs/providers/NOMBRE_SERVICIO.md` siguiendo la misma estructura que los proveedores existentes:

- [`docs/providers/SPOTIFY.md`](./providers/SPOTIFY.md) — ejemplo de referencia
- [`docs/providers/YTMUSIC.md`](./providers/YTMUSIC.md) — ejemplo de referencia

El documento debe cubrir:
1. Requisitos previos y tipo de cuenta necesaria
2. Pasos de autenticación (con capturas o instrucciones claras)
3. Cómo obtener el ID de una playlist
4. Ejemplos de uso con `playlist-migrate`
5. Limitaciones conocidas de la API del servicio
6. Solución de problemas comunes

Finalmente, añade el nuevo proveedor a la tabla de la sección **"Servicios Disponibles"** en el [`README.md`](../README.md).

---

## Checklist de Integración

```
[ ] Clase en playlist_migrate/providers/<servicio>.py que implementa MusicProvider
[ ] Exportado en playlist_migrate/providers/__init__.py
[ ] Excepciones del proyecto (NetworkError, RateLimitError) en llamadas externas
[ ] Decorator @with_retries en métodos con llamadas a APIs externas
[ ] choices en --source y --target actualizados en cli.py
[ ] Instanciación del cliente en _init_providers() de cli.py
[ ] Fixture mock_<servicio> añadida en tests/conftest.py
[ ] Tests unitarios mockeados en tests/test_<servicio>_provider.py
[ ] Documentación en docs/providers/<SERVICIO>.md
[ ] Tabla de "Servicios Disponibles" en README.md actualizada
```
