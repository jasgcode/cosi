# Choose a pack

A **pack** connects COSI to a particular simulator, sensor or robot interface. Choose one for the operation you need. A camera reader can supply an observation without granting anyone permission to move the arm.

| I want to… | Use | What it can do today |
| --- | --- | --- |
| Track one joint without a simulator | [Python experiments](../python.md) | Built-in scripted Python or Rust mock. No pack installation required. |
| Apply joint targets to a simulated arm | [MuJoCo execution](../../packs/sim/README.md#lockstep-execution-in-mujoco) | Step a dedicated simulation, cancel a hold and inspect the measured pose. |
| Read joints from a running simulation | [MuJoCo, Isaac Sim or Isaac Lab](../../packs/sim/README.md#capture-in-the-simulator) | Capture named joint angles. The host advances the world. |
| Inspect a UR7e recording or ROS 2 stream | [UR7e](../../packs/ur7e/README.md) | Read six joint angles. The Lyrical driver check used mock hardware. |
| Read wrist and overhead images | [RealSense](../../packs/realsense/README.md) | Bind RGB and depth sources by camera identity. The ROS trials used synthetic publishers. |
| Inspect the robot and cameras visually | [RViz](../../packs/rviz/README.md) | Display ROS topics alongside COSI. RViz does not authorize commands. |
| Read a benchmark attempt | [Embodied First Exam](../../packs/efe/README.md) | Capture public joint and body measurements. The benchmark controls resets and grading. |

The experiment runner and the packs have separate entry points. Use `cosi.experiments.run` for the scripted study. For MuJoCo, the research loop calls the supervisor and the pack directly. There is no physical arm motion pack.

## What should a pack know?

Suppose a study needs six named joint angles. The researcher specifies the required measurements. The lab selects the arm. The pack maps the native joint names into the order the study expects. A **binding** records which source supplies those values for one session.

| Input | Owner | Example |
| --- | --- | --- |
| Description | Pack author | Version, joint names and order, units, observation schema |
| Deployment | Lab | Expected arm, namespace, prefix, source and calibration reference |
| Requirements | Researcher | Position samples with a known source, optionally a verified capture age |
| Capability snapshot | Adapter | Observed publisher identity, joint names, clock and available measurements |

## Bind one observer

The UR7e reader illustrates this pattern. Each pack currently handles its own setup. Shared capability checks and automatic recording of bindings remain design goals.

1. Check reader permission. An observer needs no control grant.
2. Select one unambiguous source. Keep the first complete sample for the reader.
3. Compare the declared schema and observed source with the deployment and requirements. Reject missing capabilities with a specific reason.
4. Record the resolved binding or setup failure against the attempt. Preserve the original experiment definition.
5. Deliver the buffered sample once. Match subsequent positions by joint name, including the configured prefix. Stop if the source changes.

Keep the six values in one sample with source identity, source timestamp, clock domain and local receipt time. Only compute capture age across clocks with a verified mapping. Preserve missing measurements as gaps.

## Check compatibility

Use recorded samples to test permutations, missing joints, duplicate names, nonfinite values, timeouts and source changes. Then compare against the [official driver’s mock hardware](https://docs.universal-robots.com/Universal_Robots_ROS_Documentation/lyrical/doc/ur_robot_driver/ur_robot_driver/doc/usage/startup.html). Label each source in the evidence.

A [ROS trajectory point](https://github.com/ros2/common_interfaces/blob/lyrical/trajectory_msgs/msg/JointTrajectoryPoint.msg) specifies when to arrive. COSI’s [bounded target](command-lifecycle.md#bounded-execution) specifies how long to hold. Refuse a hold on a trajectory-only interface. An idle-looking sample cannot prove old commands have retired. See [handoff rules](../implementation-decision-tree.md#start-with-the-handoff).
