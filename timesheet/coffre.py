"""Chiffrement du jeton par Windows (DPAPI), lisible uniquement par la même session Windows.

L'adresse de Jira sert de complément : un jeton enregistré pour un serveur ne peut pas
être déchiffré pour un autre. Sur les autres systèmes, le jeton n'est pas enregistré.
"""
import base64
import ctypes
import sys

SANS_FENETRE = 0x1


class _Bloc(ctypes.Structure):
    _fields_ = [("taille", ctypes.c_uint32), ("donnees", ctypes.c_void_p)]


def disponible():
    return sys.platform == "win32"


def _appeler(fonction, donnees, complement):
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    f = getattr(crypt32, fonction)
    p = ctypes.POINTER(_Bloc)
    f.argtypes = [p, ctypes.c_void_p, p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, p]
    f.restype = ctypes.c_int
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    # Les tampons doivent rester référencés pendant l'appel.
    t1, t2 = ctypes.create_string_buffer(donnees, len(donnees)), ctypes.create_string_buffer(complement, len(complement))
    entree = _Bloc(len(donnees), ctypes.addressof(t1))
    sel = _Bloc(len(complement), ctypes.addressof(t2))
    sortie = _Bloc()
    if not f(ctypes.byref(entree), None, ctypes.byref(sel), None, None, SANS_FENETRE, ctypes.byref(sortie)):
        raise OSError("Windows n'a pas pu chiffrer ou déchiffrer le jeton.")
    try:
        return ctypes.string_at(sortie.donnees, sortie.taille)
    finally:
        kernel32.LocalFree(sortie.donnees)


def chiffrer(texte, url):
    return base64.b64encode(_appeler("CryptProtectData", texte.encode(), url.encode())).decode()


def dechiffrer(texte, url):
    return _appeler("CryptUnprotectData", base64.b64decode(texte), url.encode()).decode()
