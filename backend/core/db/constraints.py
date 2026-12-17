"""La restricción que violó un `IntegrityError`, según PostgreSQL (F7-13d16).

Se reconoce por `diag.constraint_name` del error de psycopg (`error.__cause__`), nunca buscando su
nombre en el texto: el texto cambia con la versión o el idioma del servidor, el `DETAIL` puede
traer datos de la fila (sin RLS que lo oculte) y un nombre puede contener a otro.
"""


def violated(error: BaseException) -> str | None:
    """El nombre de la restricción violada, o `None` si PostgreSQL no lo da (sin causa de psycopg,
    o un error sin restricción). Quien lo usa compara por igualdad y relanza todo lo demás."""
    name = getattr(getattr(error.__cause__, "diag", None), "constraint_name", None)
    return name if isinstance(name, str) else None
