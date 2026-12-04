"""System health: Muxxy keeps each problem its services log, sorts it by kind and priority, and later files and
fixes its own defects (docs/specs/system-health.md, epic VL-15199).

`rules` decides a problem's kind and priority from its sightings, with no input or output of its own. `store`
reads each new `service_problem` event into the planner's tables and works out every problem again at each sweep.
"""
