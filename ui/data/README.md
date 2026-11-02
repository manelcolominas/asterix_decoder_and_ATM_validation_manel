# Offline map data

`ne_50m_admin_0_countries.geojson` is the Natural Earth 1:50m Admin 0 Countries
dataset, distributed as GeoJSON by the
[Natural Earth Vector repository](https://github.com/nvkelso/natural-earth-vector).
Natural Earth data is public domain; see its
[terms of use](https://www.naturalearthdata.com/about/terms-of-use/).

The application reads this file locally at startup. It does not fetch map tiles
or contact a map service. To update the dataset, download a compatible
Natural Earth Admin 0 Countries GeoJSON and replace
`ne_50m_admin_0_countries.geojson` in this directory. The map uses polygon or
multipolygon geometries and the `ADMIN`/`NAME`, `LABEL_X`, `LABEL_Y`, and
`LABELRANK` properties.

The current data can be downloaded again from PowerShell:

```powershell
Invoke-WebRequest `
  -Uri "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_50m_admin_0_countries.geojson" `
  -OutFile "ui\data\ne_50m_admin_0_countries.geojson"
```

The map projects geographic coordinates to spherical Web Mercator
(EPSG:3857), clamped to its conventional latitude limit. Natural Earth's 1:50m
scale is intended for regional and global context, not detailed airport
approach charts.
