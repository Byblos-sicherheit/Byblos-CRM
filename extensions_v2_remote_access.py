"""Remote-Zugang / Netzwerk-Status (nachgebaut, Stufe C). Zeigt nur lokale Netzwerkdaten und empfiehlt VPN.
Öffnet keine Ports und fragt keine externen Dienste ab."""
import ipaddress
import socket

import streamlit as st

STREAMLIT_PORT = 8501
API_PORT = 8000


def local_addresses():
    """IP-Adressen dieses Rechners (ohne Netzabfrage nach außen)."""
    addrs = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            addrs.add(info[4][0])
    except socket.gaierror:
        pass
    return sorted(a for a in addrs if not a.startswith("127.") and a != "::1")


def classify(addr):
    ip = ipaddress.ip_address(addr.split("%")[0])
    if ip.is_loopback:
        return "nur dieser Rechner"
    if ip.version == 4 and ip in ipaddress.ip_network("100.64.0.0/10"):
        return "VPN (z. B. Tailscale)"
    if ip.is_private or ip.is_link_local:
        return "lokales Netz"
    return "öffentlich – prüfen!"


def port_open(host, port, timeout=0.3):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def page_network_access(run, df, get_setting, set_setting):
    st.header("🌐 Remote-Zugang & Netzwerk-Status")
    c1, c2, c3 = st.columns(3)
    c1.metric("Rechnername", socket.gethostname())
    c2.metric("CRM (Port 8501)", "läuft" if port_open("127.0.0.1", STREAMLIT_PORT) else "–")
    c3.metric("API (Port 8000)", "läuft" if port_open("127.0.0.1", API_PORT) else "aus")
    addrs = local_addresses()
    if addrs:
        st.subheader("Adressen dieses Rechners")
        for a in addrs:
            st.write(f"`{a}` – {classify(a)}" + (f" → im Büro-WLAN: http://{a}:{STREAMLIT_PORT}" if classify(a) == "lokales Netz" else ""))
    st.subheader("Von unterwegs zugreifen – sicher")
    st.markdown(
        "1. **Keine Portfreigabe im Router** für 8501/8000 – sonst ist die Kundendatenbank aus dem Internet erreichbar.\n"
        "2. **VPN nutzen**: WireGuard (oft direkt in der FRITZ!Box) oder Tailscale. Handy/Laptop verbinden sich ins Büronetz, "
        "dann die Adresse „lokales Netz“ von oben öffnen.\n"
        "3. Für alle Konten Zwei-Faktor-Anmeldung einschalten (Sicherheit → Zwei-Faktor-Auth).\n"
        "4. Server-PC: automatische Updates an, Bildschirmsperre, Datensicherung extern."
    )
    method = get_setting("remote_access_method", "") or ""
    options = ["", "kein Fernzugriff", "WireGuard (Router)", "Tailscale", "anderes VPN"]
    choice = st.selectbox("Eingerichteter Fernzugriff (zur Dokumentation)", options,
                          index=options.index(method) if method in options else 0, format_func=lambda o: o or "–")
    if choice != method and st.button("Speichern"):
        set_setting("remote_access_method", choice)
        st.success("Gespeichert.")
