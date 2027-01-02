import { useState, type ReactNode } from "react";
import { Combobox, InputBase, useCombobox } from "@mantine/core";
import { modelName, modelPrice, type PricedModel } from "../display";
import "./ModelMenu.css";

// A model a menu offers: the name a service knows it by, such as claude:claude-opus-5-6, and what the gateway's
// catalog lists for it, which its price is written from. A model the catalog does not list shows no price.
export interface MenuModel {
  value: string;
  listed?: PricedModel;
  // An earlier version of a model the list also holds. The menu folds these under "Show older versions".
  older?: boolean;
}

// The option for no model of one's own, such as "Muxxy's choice": its words, and the model it stands for now.
export interface MenuDefault {
  label: string;
  model?: MenuModel | null;
}

// The value of the option for no model of one's own, inside the list, where an option's value cannot be empty.
const DEFAULT = "default:";
// The value of the option that shows the older versions. Picking it picks no model, and the list stays open.
const OLDER = "older:";

const priceOf = (model: MenuModel) => (model.listed ? modelPrice(model.listed) : "");

// A line of the menu: what it is on the left, and what goes with it on the right.
function Line({ name, detail }: { name: string; detail: string }) {
  return (
    <span className="mh-model-menu-line">
      <span className="mh-model-menu-name">{name}</span>
      {detail && <span className="mh-model-menu-detail">{detail}</span>}
    </span>
  );
}

// The one menu a model is picked from. Closed, it shows the model's name and its price under it. Open, it lists each
// model with its price on the right, in the order given. With `first`, an option for no model of one's own leads the
// list, names the model it stands for, and is what the menu shows for a value the list lacks. Picking that option
// gives "". Models marked `older` stay out of the list until the person picks "Show older versions", unless the model
// picked now is one of them or the list holds nothing else. The menu saves nothing itself: the caller's control does
// (InlineField's menu kind).
export function ModelMenu({ label, value, models, first, empty, onChange, disabled, marks, opened, onOpened }: {
  // Names the menu for a screen reader, which reads the model picked after it.
  label: string;
  value: string;
  models: MenuModel[];
  first?: MenuDefault;
  // What the closed menu says while no model is picked and it has no `first`, such as "Add a model".
  empty?: string;
  onChange: (value: string) => void;
  disabled?: boolean;
  // What the caller's control shows of a save, at the menu's right: that it is going, or that it is done.
  marks?: ReactNode;
  // Whether the list is open, for a caller that opens it for the person, with what it does when that changes. Left
  // out, the menu opens and closes by itself.
  opened?: boolean;
  onOpened?: (opened: boolean) => void;
}) {
  const combobox = useCombobox({
    opened,
    onOpenedChange: onOpened,
    onDropdownClose: () => combobox.resetSelectedOption(),
    // The arrow keys move from the option picked now, which the open list shows filled (ModelMenu.css).
    onDropdownOpen: () => combobox.updateSelectedOptionIndex("active"),
  });
  const picked = models.find((model) => model.value === value) ?? (first || !value ? null : { value });
  const [asked, setAsked] = useState(false);
  const older = asked || !!models.find((model) => model.value === value)?.older || models.every((model) => model.older);
  const listed = older ? models : models.filter((model) => !model.older);
  const stands = first?.model ?? null;
  const shown = picked
    ? { name: modelName(picked.value), under: priceOf(picked) }
    : { name: first?.label ?? empty ?? "", under: stands ? [modelName(stands.value), priceOf(stands)].filter(Boolean).join(", ") : "" };
  return (
    <Combobox
      store={combobox}
      disabled={disabled}
      onOptionSubmit={(next) => {
        if (next === OLDER) return setAsked(true);
        combobox.closeDropdown();
        onChange(next === DEFAULT ? "" : next);
      }}
    >
      <Combobox.Target targetType="button">
        <InputBase
          component="button"
          type="button"
          pointer
          multiline
          disabled={disabled}
          aria-label={picked || first ? `${label}: ${shown.name}` : label}
          className="mh-model-menu"
          rightSection={<Combobox.Chevron />}
          rightSectionPointerEvents="none"
          onClick={() => combobox.toggleDropdown()}
        >
          <span className="mh-model-menu-line">
            <span className="mh-model-menu-shown">
              <span className={picked || first ? "mh-model-menu-name" : "mh-model-menu-empty"}>{shown.name}</span>
              {shown.under && <span className="mh-model-menu-detail">{shown.under}</span>}
            </span>
            {marks && <span className="mh-model-menu-marks">{marks}</span>}
          </span>
        </InputBase>
      </Combobox.Target>
      <Combobox.Dropdown>
        <Combobox.Options aria-label={label} className="mh-model-menu-options">
          {first && (
            <Combobox.Option value={DEFAULT} active={!picked} aria-selected={!picked}>
              <Line name={first.label} detail={stands ? modelName(stands.value) : ""} />
            </Combobox.Option>
          )}
          <Combobox.Group className={first ? "mh-model-menu-models" : undefined}>
            {listed.map((model) => (
              <Combobox.Option key={model.value} value={model.value} active={model.value === picked?.value} aria-selected={model.value === picked?.value}>
                <Line name={modelName(model.value)} detail={priceOf(model)} />
              </Combobox.Option>
            ))}
          </Combobox.Group>
          {!older && listed.length < models.length && (
            <Combobox.Option value={OLDER} aria-selected={false} className="mh-model-menu-older">Show older versions</Combobox.Option>
          )}
        </Combobox.Options>
      </Combobox.Dropdown>
    </Combobox>
  );
}
