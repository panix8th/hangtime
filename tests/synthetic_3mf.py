"""A small Bambu-like project 3MF built from text, so tests need no model file.

Two objects on two plates, laid out like a Bambu Studio 02.09.02.62 save:

- Object 5 "Cube" on plate 1, filament 2. A 10 x 10 x 30 mm box whose
  component transform stretches y to 20 mm and whose build item turns it
  90 degrees about X, so it stands 20 mm tall. It has object overrides, a part
  override and a modifier part with filament 3 that reaches far past the box.
- Object 3 "Tower" on plate 2, filament 1. A 5 x 5 x 40 mm box.

model_settings.config lists the cube first, 3dmodel.model lists the tower
first: Bambu's object list (and so layer_heights_profile.txt) follows
3dmodel.model. Plate 2 comes first in model_settings.config.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

SETTINGS = {
    "printer_settings_id": "Test printer",
    "print_settings_id": "Test process",
    "layer_height": "0.2",
    "wall_loops": "2",
    "sparse_infill_density": "15%",
    "filament_colour": ["#FFFFFF", "#000000", "#FF0000"],
    "filament_map": ["1", "1", "1"],
    "extruder_type": ["Direct Drive", "Bowden"],
    "nozzle_volume_type": ["Standard", "High Flow"],
    "print_extruder_id": ["1", "1", "2", "2"],
    "print_extruder_variant": ["Direct Drive Standard", "Direct Drive High Flow", "Bowden Standard", "Bowden High Flow"],
    "outer_wall_speed": ["200", "210", "220", "230"],
    "overhang_2_4_speed": ["50", "51", "52", "53"],
    "machine_start_gcode": "G28\nG1 Z5 ; a long multi-line value that tables must cut short",
}

MODEL_SETTINGS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<config>
  <object id="5">
    <metadata key="name" value="Cube"/>
    <metadata key="extruder" value="2"/>
    <metadata key="wall_loops" value="6"/>
    <metadata key="overhang_2_4_speed" value="8,9,10,11"/>
    <metadata face_count="12"/>
    <part id="1" subtype="normal_part">
      <metadata key="name" value="Cube"/>
      <metadata key="matrix" value="1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"/>
      <metadata key="source_file" value="cube.stl"/>
      <metadata key="sparse_infill_density" value="40%"/>
      <mesh_stat edges_fixed="0" degenerate_facets="0"/>
    </part>
    <part id="2" subtype="modifier_part">
      <metadata key="name" value="Modifier"/>
      <metadata key="extruder" value="3"/>
    </part>
  </object>
  <object id="3">
    <metadata key="name" value="Tower"/>
    <metadata key="extruder" value="1"/>
    <metadata face_count="12"/>
    <part id="4" subtype="normal_part">
      <metadata key="name" value="Tower"/>
    </part>
  </object>
  <plate>
    <metadata key="plater_id" value="2"/>
    <metadata key="plater_name" value="Second"/>
    <metadata key="filament_maps" value="1 2 2"/>
    <metadata key="thumbnail_file" value="Metadata/plate_2.png"/>
    <model_instance>
      <metadata key="object_id" value="3"/>
      <metadata key="instance_id" value="0"/>
    </model_instance>
  </plate>
  <plate>
    <metadata key="plater_id" value="1"/>
    <metadata key="filament_maps" value="1 2 1"/>
    <metadata key="thumbnail_file" value="Metadata/plate_1.png"/>
    <model_instance>
      <metadata key="object_id" value="5"/>
      <metadata key="instance_id" value="0"/>
    </model_instance>
  </plate>
</config>
"""

MODEL_XML = """<?xml version="1.0" encoding="UTF-8"?>
<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" requiredextensions="p">
 <metadata name="Application">BambuStudio-02.09.02.62</metadata>
 <resources>
  <object id="3" type="model">
   <components>
    <component p:path="/3D/Objects/object_2.model" objectid="4" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>
   </components>
  </object>
  <object id="5" type="model">
   <components>
    <component p:path="/3D/Objects/object_1.model" objectid="1" transform="1 0 0 0 2 0 0 0 1 0 0 0"/>
    <component p:path="/3D/Objects/object_1.model" objectid="2" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>
   </components>
  </object>
 </resources>
 <build>
  <item objectid="3" transform="1 0 0 0 1 0 0 0 1 100 100 0" printable="1"/>
  <item objectid="5" transform="1 0 0 0 0 1 0 -1 0 50 50 10" printable="1"/>
 </build>
</model>
"""


def box(object_id: int, size: tuple[float, float, float], origin: tuple[float, float, float] = (0, 0, 0)) -> str:
    """A mesh object with the 8 corners of a box (the triangles don't matter to the reader)."""
    corners = [
        (origin[0] + i * size[0], origin[1] + j * size[1], origin[2] + k * size[2])
        for i in (0, 1)
        for j in (0, 1)
        for k in (0, 1)
    ]
    vertices = "\n".join(f'     <vertex x="{x:g}" y="{y:g}" z="{z:g}"/>' for x, y, z in corners)
    return (
        f'  <object id="{object_id}" type="model">\n   <mesh>\n    <vertices>\n{vertices}\n    </vertices>\n'
        '    <triangles>\n     <triangle v1="0" v2="1" v3="2"/>\n    </triangles>\n   </mesh>\n  </object>\n'
    )


def mesh_file(*objects: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">\n'
        f" <resources>\n{''.join(objects)} </resources>\n</model>\n"
    )


ENTRIES: dict[str, bytes] = {
    "[Content_Types].xml": b'<?xml version="1.0" encoding="UTF-8"?><Types/>',
    "_rels/.rels": b'<?xml version="1.0" encoding="UTF-8"?><Relationships/>',
    "3D/3dmodel.model": MODEL_XML.encode(),
    "3D/Objects/object_1.model": mesh_file(box(1, (10, 10, 30)), box(2, (1, 100, 1), (0, -50, 0))).encode(),
    "3D/Objects/object_2.model": mesh_file(box(4, (5, 5, 40))).encode(),
    "Metadata/project_settings.config": json.dumps(SETTINGS, indent=4).encode(),
    "Metadata/model_settings.config": MODEL_SETTINGS_XML.encode(),
    # Position 1 is the tower (40 mm), position 2 the cube (20 mm, within Bambu's 0.001 mm).
    "Metadata/layer_heights_profile.txt": b"object_id=1|0.2;0.2;40;0.2\nobject_id=2|0.2;0.1;20.0005;0.1\n",
    # Two instances named "Cube": the smaller area counts.
    "Metadata/plate_1.json": json.dumps(
        {"bbox_objects": [{"area": 120.5, "id": 99, "name": "Cube"}, {"area": 80.0, "id": 100, "name": "Cube"}]}
    ).encode(),
    "Metadata/plate_1.png": b"\x89PNG\r\n\x1a\n",
}


def make_project(path: Path, changes: dict[str, bytes | str | None] | None = None) -> Path:
    """Write the test project to path. changes replaces entries (None removes one, new names are added)."""
    entries = dict(ENTRIES)
    for name, data in (changes or {}).items():
        if data is None:
            entries.pop(name, None)
        else:
            entries[name] = data.encode() if isinstance(data, str) else data
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return path


def settings_with(**changes: object) -> str:
    """project_settings.config with some values changed."""
    return json.dumps({**SETTINGS, **changes}, indent=4)


# Project values for every setting the rules read; none of them fires a rule.
RULE_SETTINGS = {
    "enable_overhang_speed": ["1", "1", "1", "1"],
    "overhang_3_4_speed": ["30", "30", "30", "30"],
    "overhang_4_4_speed": ["10", "10", "10", "10"],
    "overhang_totally_speed": ["10", "10", "10", "10"],
    "enable_support": "1",
    "support_base_pattern_spacing": "2.5",
    "support_interface_top_layers": "2",
    "top_shell_layers": "5",
    "top_shell_thickness": "1",
    "ironing_type": "no ironing",
    "brim_type": "auto_brim",
    "brim_width": "5",
    "inner_wall_speed": ["300", "300", "300", "300"],
    "sparse_infill_speed": ["270", "270", "270", "270"],
    "internal_solid_infill_speed": ["250", "250", "250", "250"],
    "support_speed": ["150", "150", "150", "150"],
}

_CUBE_OVERRIDES = (
    '    <metadata key="wall_loops" value="6"/>\n    <metadata key="overhang_2_4_speed" value="8,9,10,11"/>\n'
)


def model_settings_with(cube_overrides: dict[str, str]) -> str:
    """model_settings.config with these object overrides for the cube instead of its own."""
    lines = "".join(f'    <metadata key="{key}" value="{value}"/>\n' for key, value in cube_overrides.items())
    return MODEL_SETTINGS_XML.replace(_CUBE_OVERRIDES, lines)
