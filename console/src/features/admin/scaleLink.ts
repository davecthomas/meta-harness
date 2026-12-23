// The Scale and cost page keeps the size picked in its address, so a link can open it at one. A link can open one of its
// auto-scaling fields too, by the setting's key.
export const SIZE_PARAM = "size";
export const FIELD_PARAM = "field";

// The Scale and cost page with this machine type picked, or as it opens when none is given.
export function scaleAt(machineType: string | undefined): string {
  return machineType ? `/sysadmin/scale?${SIZE_PARAM}=${encodeURIComponent(machineType)}` : "/sysadmin/scale";
}

// The Scale and cost page with this auto-scaling field open, or as it opens when none is given.
export function scaleField(field: string | undefined): string {
  return field ? `/sysadmin/scale?${FIELD_PARAM}=${encodeURIComponent(field)}` : "/sysadmin/scale";
}
