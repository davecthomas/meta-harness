import { useEffect, useRef, useState, type CSSProperties } from "react";
import { CloseButton, TextInput } from "@mantine/core";
import { useDebouncedValue } from "@mantine/hooks";
import { IconSearch } from "@tabler/icons-react";

// How long typing pauses before the text is searched for.
const PAUSE_MS = 250;

// The search box of a page that keeps its search in the address: what is typed is searched for once typing pauses, on
// Enter and when the field is cleared. value: the search the address holds, so one changed there (Clear filters, Back)
// fills the field again. onSearch: gets the new search with no space around it, "" for none. again: Enter on the search
// that is already shown, for a page that can run it once more.
export function SearchField({ value, onSearch, again, label, placeholder, maxLength, size, style }: {
  value: string;
  onSearch: (search: string) => void;
  again?: () => void;
  label: string;
  placeholder: string;
  maxLength?: number;
  size?: "xs" | "sm";
  style?: CSSProperties;
}) {
  const [typed, setTyped] = useState(value);
  const [settled, cancel] = useDebouncedValue(typed, PAUSE_MS);
  // The search last given to the page, so one the page changed by itself is told from one typed here.
  const written = useRef(value);
  const write = (text: string) => {
    const search = text.trim();
    if (search === written.current) return false;
    written.current = search;
    onSearch(search);
    return true;
  };
  useEffect(() => {
    write(settled);
  }, [settled]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (value === written.current) return;
    // Changed outside the field: what was typed and not yet searched for is dropped, not written over it.
    cancel();
    written.current = value;
    setTyped(value);
  }, [value]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <TextInput
      size={size}
      aria-label={label}
      placeholder={placeholder}
      maxLength={maxLength}
      leftSection={<IconSearch size={14} />}
      value={typed}
      onChange={(e) => setTyped(e.currentTarget.value)}
      onKeyDown={(e) => {
        if (e.key === "Enter" && !write(typed) && typed.trim()) again?.();
      }}
      rightSection={typed ? <CloseButton size="sm" aria-label="Clear search" onClick={() => { setTyped(""); write(""); }} /> : null}
      style={style}
    />
  );
}
