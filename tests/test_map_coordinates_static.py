"""Coordenadas del mapa: qué se puede pegar en «Ir a coordenadas» y qué se lee bajo el puntero."""

from __future__ import annotations

from pathlib import Path

from .app_js import run


def test_accepts_the_ways_a_position_is_written(tmp_path: Path) -> None:
    wanted = {
        "1234, 5678": [1234, 5678],
        "1234;5678": [1234, 5678],
        "  1234   5678  ": [1234, 5678],
        "0 0": [0, 0],
        "+12.5, .5": [12.5, 0.5],
        "4.460, 12.190": [4460, 12190],
        "4460.123, 190.456": [4460.123, 190.456],
        # Lo que copia el propio mapa y lo que enseña bajo el puntero.
        "7500, 7500": [7500, 7500],
        "X 4000 · Z 12000": [4000, 12000],
        "x: 4000, z: 12000": [4000, 12000],
        "X=4000 Z=12000": [4000, 12000],
        # Una línea del .ADM: la altura va detrás de X y Z, y no cuenta.
        "pos=<9100.4, 2200.6, 13.2>": [9100.4, 2200.6],
        "<9100.4, 2200.6, 13.2>": [9100.4, 2200.6],
        # Fuera del mapa, pero bien escrita: de eso avisa el formulario con el tamaño del mundo.
        "-1, 99999": [-1, 99999],
    }
    got = run(tmp_path, "return data.map(parseMapCoordinates);", list(wanted))
    assert dict(zip(wanted, got)) == wanted


def test_rejects_what_is_not_a_position(tmp_path: Path) -> None:
    bad = ["", "   ", "1234", "hola", "1 2 3 4", "12a, 5", "1e3, 10", "0x10, 5", "Infinity, 1", "NaN NaN", "1..2, 3", "X 1", "<>", "1,, 2"]
    got = run(tmp_path, "return data.map(parseMapCoordinates);", bad)
    assert dict(zip(bad, got)) == dict.fromkeys(bad)


def test_the_edges_belong_to_the_map(tmp_path: Path) -> None:
    points = [[0, 0], [15360, 15360], [15360.1, 5], [5, 15361], [-0.1, 5], [5, -1]]
    got = run(tmp_path, "camera.size = 15360; return data.map(([x, z]) => withinMap(x, z));", points)
    assert got == [True, True, False, False, False, False]


def test_the_readout_follows_the_pointer_and_keeps_the_last_point(tmp_path: Path) -> None:
    body = """
      const readout = { data: "" }, copy = $("#map-copy-coordinates");
      $("#map-coords").firstChild = readout;
      const seen = () => [readout.data, copy.disabled];
      camera.size = 1000;
      // Un mapa de 100 × 100 píxeles que cubre el mundo entero: 10 m por píxel y el norte arriba.
      const view = { w: 100, h: 100, left: 0, top: 0, scale: 0.1 };
      const out = [(renderMapCoordinates(view), seen())];
      mapPointer = { x: 25, y: 40 };
      out.push([renderMapCoordinates(view), ...seen()]);
      mapPointer = { x: 130, y: 40 }; // En el margen, fuera del mundo.
      out.push([renderMapCoordinates(view), ...seen()]);
      mapPointer = null; // El puntero sale del mapa.
      out.push([renderMapCoordinates(view), ...seen(), lastMapCoordinates]);
      return out;
    """
    empty = "X — · Z —"
    assert run(tmp_path, body) == [
        [empty, True],
        [[250, 600], "X 250 · Z 600", False],
        [None, empty, True],
        [None, "X 250 · Z 600", False, [250, 600]],
    ]


def test_the_marker_can_be_removed_without_the_events_view(tmp_path: Path) -> None:
    """El panel local no tiene Eventos, pero sí «Ir a coordenadas»: el botón de quitar la marca es del mapa."""
    body = """
      setupMap();
      $("#event-context").hidden = false;
      $("#event-dismiss").onclick();
      return $("#event-context").hidden;
    """
    assert run(tmp_path, body) is True
