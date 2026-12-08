"""MEDIA-12b (#1396): los nombres antiguos de zona horaria y la zona que nombran.

La app acepta las zonas de `zoneinfo.available_timezones()` (las del paquete `tzdata` de Python,
con sus alias antiguos). La imagen `postgres:18.6` (Debian 13) no trae esos alias (van en el
paquete `tzdata-legacy`): con 97 `now() AT TIME ZONE 'US/Eastern'` da `22023`, y los otros 16
(`CET`, `EST5EDT`, `UCT`…) los toma como abreviatura o regla POSIX, no como la zona (`CET`: sin
horario de verano). Al fijar una zona se guarda la que nombran (`US/Eastern` → `America/New_York`):
la misma hora con un mismo juego de datos, y un nombre que la base conoce.

La tabla: cada nombre aceptado que falta en `/usr/share/zoneinfo` de `postgres:18.6`, con el
destino de su enlace (`L destino alias`) en el `tzdata.zi` del paquete `tzdata` 2026.4. Cuatro
destinos son el nombre más cercano, enlace a su vez en el paquete y zona en PostgreSQL (`Iceland` →
`Atlantic/Reykjavik`, `Pacific/Ponape` → `Pacific/Pohnpei`, `Pacific/Truk` → `Pacific/Chuuk`,
`Antarctica/South_Pole` → `Antarctica/McMurdo`). Las cuatro zonas de System V (`CST6CDT`,
`EST5EDT`, `MST7MDT`, `PST8PDT`) son enlaces de IANA desde 2024b y dan la misma hora que su destino
desde 1970. `test_timezone_aliases.py` comprueba con los datos del paquete que cada alias da la
misma hora que su zona de 1970 a 2040, y contra la base de test que toda zona aceptada, ya
normalizada, está en `pg_timezone_names` con el desfase de `zoneinfo`.

Los datos del sistema y los del paquete pueden no coincidir, en cualquier sentido: antes, Python
leía un alias del paquete (Debian 13 no trae `tzdata-legacy`); ahora lee la zona canónica de los
datos del sistema de la imagen, como PostgreSQL (#1400).

Una fila nueva en la tabla necesita también una migración de datos NUEVA: la `0015` ya corrió.
"""

_TABLE = """
Africa/Asmera Africa/Nairobi
America/Argentina/ComodRivadavia America/Argentina/Catamarca
America/Buenos_Aires America/Argentina/Buenos_Aires
America/Catamarca America/Argentina/Catamarca
America/Cordoba America/Argentina/Cordoba
America/Fort_Wayne America/Indiana/Indianapolis
America/Godthab America/Nuuk
America/Indianapolis America/Indiana/Indianapolis
America/Jujuy America/Argentina/Jujuy
America/Knox_IN America/Indiana/Knox
America/Louisville America/Kentucky/Louisville
America/Mendoza America/Argentina/Mendoza
America/Rosario America/Argentina/Cordoba
Antarctica/South_Pole Antarctica/McMurdo
Asia/Ashkhabad Asia/Ashgabat
Asia/Calcutta Asia/Kolkata
Asia/Choibalsan Asia/Ulaanbaatar
Asia/Chungking Asia/Shanghai
Asia/Dacca Asia/Dhaka
Asia/Katmandu Asia/Kathmandu
Asia/Macao Asia/Macau
Asia/Rangoon Asia/Yangon
Asia/Saigon Asia/Ho_Chi_Minh
Asia/Thimbu Asia/Thimphu
Asia/Ujung_Pandang Asia/Makassar
Asia/Ulan_Bator Asia/Ulaanbaatar
Atlantic/Faeroe Atlantic/Faroe
Australia/ACT Australia/Sydney
Australia/LHI Australia/Lord_Howe
Australia/NSW Australia/Sydney
Australia/North Australia/Darwin
Australia/Queensland Australia/Brisbane
Australia/South Australia/Adelaide
Australia/Tasmania Australia/Hobart
Australia/Victoria Australia/Melbourne
Australia/West Australia/Perth
Brazil/Acre America/Rio_Branco
Brazil/DeNoronha America/Noronha
Brazil/East America/Sao_Paulo
Brazil/West America/Manaus
CET Europe/Brussels
CST6CDT America/Chicago
Canada/Atlantic America/Halifax
Canada/Central America/Winnipeg
Canada/Eastern America/Toronto
Canada/Mountain America/Edmonton
Canada/Newfoundland America/St_Johns
Canada/Pacific America/Vancouver
Canada/Saskatchewan America/Regina
Canada/Yukon America/Whitehorse
Chile/Continental America/Santiago
Chile/EasterIsland Pacific/Easter
Cuba America/Havana
EET Europe/Athens
EST America/Panama
EST5EDT America/New_York
Egypt Africa/Cairo
Eire Europe/Dublin
Europe/Kiev Europe/Kyiv
Europe/Uzhgorod Europe/Kyiv
Europe/Zaporozhye Europe/Kyiv
GB Europe/London
GB-Eire Europe/London
GMT+0 Etc/GMT
GMT-0 Etc/GMT
GMT0 Etc/GMT
Greenwich Etc/GMT
HST Pacific/Honolulu
Hongkong Asia/Hong_Kong
Iceland Atlantic/Reykjavik
Iran Asia/Tehran
Israel Asia/Jerusalem
Jamaica America/Jamaica
Japan Asia/Tokyo
Kwajalein Pacific/Kwajalein
Libya Africa/Tripoli
MET Europe/Brussels
MST America/Phoenix
MST7MDT America/Denver
Mexico/BajaNorte America/Tijuana
Mexico/BajaSur America/Mazatlan
Mexico/General America/Mexico_City
NZ Pacific/Auckland
NZ-CHAT Pacific/Chatham
Navajo America/Denver
PRC Asia/Shanghai
PST8PDT America/Los_Angeles
Pacific/Enderbury Pacific/Kanton
Pacific/Ponape Pacific/Pohnpei
Pacific/Truk Pacific/Chuuk
Poland Europe/Warsaw
Portugal Europe/Lisbon
ROC Asia/Taipei
ROK Asia/Seoul
Singapore Asia/Singapore
Turkey Europe/Istanbul
UCT Etc/UTC
US/Alaska America/Anchorage
US/Aleutian America/Adak
US/Arizona America/Phoenix
US/Central America/Chicago
US/East-Indiana America/Indiana/Indianapolis
US/Eastern America/New_York
US/Hawaii Pacific/Honolulu
US/Indiana-Starke America/Indiana/Knox
US/Michigan America/Detroit
US/Mountain America/Denver
US/Pacific America/Los_Angeles
US/Samoa Pacific/Pago_Pago
Universal Etc/UTC
W-SU Europe/Moscow
WET Europe/Lisbon
Zulu Etc/UTC
"""
LEGACY_ZONES: dict[str, str] = dict(row.split() for row in _TABLE.strip().splitlines())


def canonical_zone(name: str) -> str:
    """La zona que la base conoce para un nombre ya aceptado: la misma si no es un alias antiguo."""
    return LEGACY_ZONES.get(name, name)
