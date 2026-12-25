from .app_js import run


def test_measure_distance_in_world_coordinates(tmp_path):
    result = run(tmp_path, """
      camera.size = 15360;
      setMeasurement([]);
      const output = $("#map-distance");
      measurePoint(10, 10);
      measurePoint(10, -1);
      const start = measurement.length;
      measurePoint(310, 410);
      const short = output.textContent;
      measurePoint(0, 0);
      measurePoint(900, 1200);
      const long = output.textContent;
      setMeasurement(null);
      return [start, short, long, output.hidden];
    """)
    assert result == [1, "500 m", "1,5 km", True]
