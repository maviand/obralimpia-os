#!/bin/sh
# Respaldo diario a las 2:00 (hora de Santo Domingo): base de datos y fotos de conduces.
# Guarda 30 días en ./respaldos. Copie esa carpeta fuera del servidor (Google Drive, S3) cada semana.
while true; do
  ahora=$(date +%s)
  manana=$(date -d "tomorrow 02:00" +%s)
  sleep $((manana - ahora))
  d=$(date +%F)
  pg_dump -h db -U obralimpia -Fc obralimpia > "/respaldos/obralimpia-$d.dump"
  tar czf "/respaldos/fotos-$d.tar.gz" -C /datos fotos 2>/dev/null
  find /respaldos -name 'obralimpia-*.dump' -mtime +30 -exec rm {} \;
  find /respaldos -name 'fotos-*.tar.gz' -mtime +30 -exec rm {} \;
done
