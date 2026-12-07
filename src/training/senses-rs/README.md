# hssenses: wall checks for the training senses

The training scripts ask which heroes, deployables and walls each agent can
see, hundreds of times a decision. This package answers those questions in
Rust, many at once. It is separate from the kernel and changes nothing in it:
it reads the build with the kernel's own loader, rebuilds the walls from what
`hskernel` reports, and uses the kernel's own ray code, so its answers are the
ones `Match.sees`, `Match.raycast` and `Match.lidar` give.

## Install

From the project folder, after installing hskernel:

    pip install ./src/training/senses-rs

Run that again after changing anything here or in `src/kernel-rs`.

## Use

```python
import hssenses

scene = hssenses.Scene("config/sample/builds/koth.yaml")   # once per build
scene.entities                    # per hero in the build: the deployables it can make

view = scene.view(match.things(), heroes)    # the walls now; heroes = each seat's "hero" column
view.visibility(positions, candidates)       # n by n: 1 where a's eyes see b's chest
view.blocked(origins, directions, distances) # 1 where a wall cuts a ray short
view.lidar(positions, yaws, rays, columns, max_distance)
```

Deployables are placed where `Match.things()` reports them. Every solid
deployable today stays where it was put, which is also where the kernel
holds it; one that moved would be placed where it is now.
