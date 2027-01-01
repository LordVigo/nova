@echo off
rem Vorlage: als lokal.cmd daneben speichern und den Ordner eintragen. lokal.cmd bleibt auf diesem PC, Git beachtet sie nicht.
rem Darin legt Nova config, notizen, logs, models und runtime an.
if not defined NOVA_DATEN set "NOVA_DATEN=D:\nova-daten"
