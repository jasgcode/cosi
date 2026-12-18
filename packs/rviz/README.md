# Inspect a UR7e and two cameras in RViz

Open the [shared RViz profile](ur7e-realsense.rviz) from the repository root in a sourced ROS 2 Lyrical shell. Use the same ROS domain and discovery settings as the drivers. The viewer needs RViz 2 with its default plugins and the UR description meshes. It runs independently of Python, Pixi and COSI.

```bash
rviz2 -d "$PWD/packs/rviz/ur7e-realsense.rviz"
```

If the lab drivers are already running, skip their launch steps. The profile subscribes directly to ROS, so you can inspect the graph before starting a study. It offers only camera, focus and selection tools. Other nodes can still command the arm.

| Display | Expected input |
| --- | --- |
| UR7e | `/robot_description` and TF transforms relative to `base_link` |
| Wrist RGB | `/lab/wrist/color/image_raw` |
| Overhead RGB | `/lab/overhead/color/image_raw` |

## Connect the arm

For a rehearsal, use the [official driver mock](../ur7e/README.md#check-the-lyrical-mock) in a separate ROS domain. Uncheck the camera displays if no cameras are publishing.

For a real arm, follow the lab’s hardware procedure and [UR driver setup](https://docs.universal-robots.com/Universal_Robots_ROS_Documentation/lyrical/doc/ur_robot_driver/ur_robot_driver/doc/usage/startup.html). Have the operator confirm the arm, controller IP and matching calibration file. If the driver needs starting, the operator can set `UR_IP` and `UR_CALIBRATION` to that IP and the absolute YAML path, then run this in a separate shell.

```bash
ros2 launch ur_robot_driver ur_control.launch.py ur_type:=ur7e \
  robot_ip:="${UR_IP:?Set UR_IP}" \
  kinematics_params_file:="${UR_CALIBRATION:?Set the calibration path}" \
  use_mock_hardware:=false headless_mode:=false \
  activate_joint_controller:=false launch_rviz:=false
```

This starts a control-capable driver with its initial joint controller inactive. Keep the arm stationary for inspection. Stop and resolve any calibration mismatch, unexpected active motion controller or duplicate joint publisher with the operator.

```bash
ros2 control list_controllers
ros2 topic info /joint_states --verbose
ros2 run tf2_ros tf2_echo base_link tool0
```

Expect one joint publisher, normally `joint_state_broadcaster`, and a transform after discovery. Stop the transform monitor with Ctrl+C. For a prefixed arm, use the actual frame IDs in the command and set **Global Options → Fixed Frame** in RViz. RViz draws the pose from TF. The [UR7e pack](../ur7e/README.md#capture-from-a-ros-test-source) reads joint states independently.

## Connect the cameras

Identify the two physical serials and assign them to `WRIST_SERIAL` and `OVERHEAD_SERIAL`. Start each [RealSense wrapper](https://github.com/realsenseai/realsense-ros) in its own sourced terminal. Use distinct serials. The leading underscore preserves a numeric serial as a string in the launch argument.

```bash
ros2 launch realsense2_camera rs_launch.py camera_namespace:=lab \
  camera_name:=wrist serial_no:="_${WRIST_SERIAL:?Set WRIST_SERIAL}" enable_color:=true
```

```bash
ros2 launch realsense2_camera rs_launch.py camera_namespace:=lab \
  camera_name:=overhead serial_no:="_${OVERHEAD_SERIAL:?Set OVERHEAD_SERIAL}" enable_color:=true
```

Verify each serial against its mounting position and look for one publisher per image. Check the two panels show the intended views.

```bash
for role in wrist overhead; do
  ros2 service call "/lab/$role/device_info" realsense2_camera_msgs/srv/DeviceInfo '{}'
  ros2 topic info "/lab/$role/color/image_raw" --verbose
done
```

Use the returned serials without the launch underscore and the node paths `/lab/wrist` and `/lab/overhead` in the [RealSense pack](../realsense/README.md#connect-ros-cameras). The panels show independent RGB images. They cannot establish synchronized exposure, camera-to-arm calibration or acceptance by COSI. Leave RViz closed for timing measurements unless viewing overhead is part of the trial.

## Adapt the view

For a different camera layout, remap the topics when opening RViz. This affects only the viewer. Configure the actual camera node paths separately in COSI.

```bash
rviz2 -d "$PWD/packs/rviz/ur7e-realsense.rviz" --ros-args \
  -r /lab/wrist/color/image_raw:=/bench/hand/color/image_raw \
  -r /lab/overhead/color/image_raw:=/bench/top/color/image_raw
```

For one camera, uncheck the unused display. For a third, add an **Image** display, select the color topic and choose **Best Effort** reliability. Use **File → Save Config As** for lab-specific settings. If a panel stays blank, check its topic and publisher with `ros2 topic info --verbose`. If only the arm is missing, check the description topic, fixed frame and TF first.
