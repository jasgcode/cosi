# Robot packs

**Current prototype.** The optional [UR7e pack](../../packs/ur7e/README.md) reads six joint positions from captured messages. It checks access, stops on clock regressions and [reports gaps between numbered publications](../../packs/ur7e/README.md#reading-continuity). The capture helper and pack passed a [Lyrical driver mock check](../../packs/ur7e/README.md#check-the-lyrical-mock). The [RealSense pack](../../packs/realsense/README.md) binds multiple RGB and depth sources to the camera buffers. Its Lyrical trials used synthetic publishers.

Use the [MuJoCo and Isaac adapters](../../packs/sim/README.md) for named joint positions from a simulation you own, and [MuJoCo lockstep execution](../../packs/sim/README.md#lockstep-execution-in-mujoco) for position-servo control against a `Plant` subprocess or double. Use the [Embodied First Exam pack](../../packs/efe/README.md) for a benchmark’s public proprioception. The exam service controls observation access and timing even if the underlying physics engine is familiar. The core experiment runner still uses the Python and Rust mocks.

The [optional RViz view](../../packs/rviz/README.md) reads ROS topics alongside the packs. Its displays provide a visual check of the setup. Pack binding, authorization and evidence collection remain separate.

**Design direction.** Shared capability resolution, automatic recording of bindings and hardware motion conformance remain proposed.

## What should a pack know?

A study requests six named joint positions in radians. A lab selects one arm. A pack translates the deployment’s native data into the study’s representation. COSI decides whether the available evidence meets the study’s requirements. Keeping endpoint discovery inside the adapter and compatibility checks inside COSI prevents different backends from silently applying different acceptance rules, and keeps read-only observation packs distinct from control-capable packs.

| Input | Owner | Example |
| --- | --- | --- |
| Description | Pack author | Version, joint names and order, units, observation schema |
| Deployment | Lab | Expected arm, namespace, prefix, source and calibration reference |
| Requirements | Researcher | Position samples with a known source, optionally a verified capture age |
| Capability snapshot | Adapter | Observed publisher identity, joint names, clock and available measurements |

## Bind one observer

1. Check reader permission. An observer needs no control grant.
2. Probe one unambiguous source with a bounded wait. Buffer the first complete sample.
3. Compare the declared schema and observed source with the deployment and requirements. Reject missing capabilities with a specific reason (`describe` → probe → resolve → admit).
4. Record the resolved binding or setup failure against the attempt. Preserve the original experiment definition.
5. Deliver the buffered sample once. Match subsequent positions by joint name, including the configured prefix. Interrupt the attempt on a publisher change.

Keep the six values in one sample with source identity, source timestamp, clock domain and local receipt time. Only compute capture age across clocks with a verified mapping. Preserve missing measurements as gaps.

## Check compatibility

Use recorded samples to test permutations, missing joints, duplicate names, nonfinite values, timeouts and source changes. Then compare against the [official driver’s mock hardware](https://docs.universal-robots.com/Universal_Robots_ROS_Documentation/lyrical/doc/ur_robot_driver/ur_robot_driver/doc/usage/startup.html). Label each source in the evidence.

A [ROS trajectory point](https://github.com/ros2/common_interfaces/blob/lyrical/trajectory_msgs/msg/JointTrajectoryPoint.msg) specifies when to arrive. COSI’s [bounded target](command-lifecycle.md#bounded-execution) specifies how long to hold. Refuse a hold on a trajectory-only interface. An idle-looking sample cannot prove old commands have retired. See [handoff rules](../implementation-decision-tree.md#start-with-the-handoff).
