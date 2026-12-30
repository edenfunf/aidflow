"use client";

import { useEffect, useState } from "react";
import type { Map as MLMap } from "maplibre-gl";
import { CategoryIcon } from "@/lib/categoryIcons";
import { categoryHex, PHASE_HEX } from "@/lib/labels";
import { atlasLayout } from "@/lib/atlasLayout";
import { publicMarkers } from "@/lib/pinGroups";
import { mapViews } from "@/lib/portalFilters";
import type { MapFeature, Phase } from "@/lib/types";

export default function IncidentMarkers({ map, features, selectedId, onGroup }: {
  map: MLMap; features: MapFeature[]; selectedId?: string | null; onGroup: (rows: MapFeature[]) => void;
}) {
  const [markers, setMarkers] = useState<ReturnType<typeof publicMarkers>>([]);
  useEffect(() => {
    const container = map.getContainer();
    let frame = 0;
    function update() {
      frame = 0;
      const { width, height, overlays, font } = atlasLayout(map);
      setMarkers(publicMarkers(features, coords => map.project(coords), width, height, overlays, font));
    }
    function schedule() {
      if (!frame) frame = requestAnimationFrame(update);
    }
    const observer = new ResizeObserver(schedule);
    container.querySelectorAll(".maplibregl-ctrl").forEach(el => observer.observe(el));
    update();
    map.on("move", schedule);
    map.on("resize", schedule);
    return () => {
      observer.disconnect();
      cancelAnimationFrame(frame);
      map.off("move", schedule);
      map.off("resize", schedule);
    };
  }, [map, features, selectedId]);

  // Official captions are laid out after React commits the incident boxes.
  useEffect(() => {
    map.getContainer().dispatchEvent(new Event("af-markers-layout"));
  }, [map, markers]);

  return <div className="incident-markers" role="group" aria-label="地圖上的災情">
    {markers.map(({ rows, text, urgent, samePoint, left, top, width, height, x, y, head, compact }) => {
      const first = rows[0];
      const p = first.properties;
      const multi = rows.length > 1;
      const unit = samePoint && p.layer === "report_clusters" ? "筆" : mapViews[p.layer].unit;
      const count = rows.length + unit;
      const selected = rows.some(row => row.id === selectedId);
      // A group has one count. Never show the first case's reporter badge on it.
      const reporters = !multi && p.layer === "incident_cases" ? Number(p.unique_reporter_count) || 0 : 0;
      const types = [...new Set(rows.map(row => row.properties.category_label))].join("、");
      const title = multi ? (samePoint ? "同一位置" : "附近") + "有" + count + "，點開查看"
        : reporters > 0 ? text + "，" + reporters + " 人回報" : text;
      const label = (urgent ? "含極高風險災情 " : "") + (multi ? count + " " + text + "，" + types + "，查看各筆災情" : text);
      const color = urgent ? "#b92e1c" : multi ? "#075952" : categoryHex(p.category);
      const rim = multi || urgent ? color : PHASE_HEX[p.phase as Phase] ?? color;
      const tipX = x - left, tipY = y - top;
      const headX = compact ? head : Math.max(23, Math.min(width - 23, tipX));
      const headY = compact ? 22 : height - 44;
      const stem = `M${headX} ${headY}L${tipX} ${tipY}`;
      const radius = compact ? 17 : multi || urgent ? 19 : 18;
      return <button type="button" key={first.id} className="incident-marker" data-map-overlay
        data-multi={multi} data-urgent={urgent} data-compact={compact} aria-pressed={selected}
        aria-label={label} title={title}
        style={{ left, top, width, height }} onClick={() => onGroup(rows)}>
        {/* Original case beacon: category disc, phase ring, stem and a ground dot.
            Only the head and caption may shift to clear a map control. */}
        <svg className="incident-beacon" aria-hidden="true" width={width} height={height}>
          <g className="af-beacon-stem" strokeLinecap="round">
            <circle cx={tipX} cy={tipY} r={selected ? 10 : 7} fill={color} fillOpacity=".18" stroke={color} strokeOpacity=".7"/>
            <path d={stem} stroke="#fff" strokeWidth={4}/>
            <path d={stem} stroke="#1d2939" strokeWidth={1.8}/>
            <circle cx={tipX} cy={tipY} r={3.5} fill="#1d2939" stroke="#fff" strokeWidth={1.6}/>
          </g>
          <g className="af-beacon-head" transform={`translate(${headX} ${headY})`}>
            <circle className="af-beacon-ring" r={radius} fill="white" stroke={rim} strokeWidth={selected ? 3.5 : 2.5}/>
            <circle r={radius - 3.3} fill={color}/>
            {multi ? <text y=".35em" textAnchor="middle" fontWeight={750} fill="white"
              fontSize={rows.length < 10 ? 16 : rows.length < 100 ? 14 : 12}>
              {rows.length}{rows.length < 100 && <tspan fontSize={10}>{unit}</tspan>}
            </text> : <g transform="translate(-10 -10)" color="white"><CategoryIcon category={p.category} size={20}/></g>}
            {(urgent || reporters > 0) && <g transform="translate(14 -12)">
              <circle r={9} fill={urgent ? "#b92e1c" : "#101828"} stroke="white" strokeWidth={1.7}/>
              <text textAnchor="middle" fontWeight={800} fill="white" y=".35em"
                fontSize={urgent ? 14 : reporters < 10 ? 12 : 9}>{urgent ? "!" : reporters > 99 ? "99+" : reporters}</text>
            </g>}
          </g>
        </svg>
        <span className="incident-caption" style={compact
          ? head < width / 2 ? { right: 0, top: 6 } : { left: 0, top: 6 }
          : { left: "50%", transform: "translateX(-50%)" }}>{text}</span>
      </button>;
    })}
  </div>;
}
