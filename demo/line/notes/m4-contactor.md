---
title: M4 / KM4 on C4
about: [M4, C4, A401]
---
"No motor feedback" on C4 means the PLC switched KM4 on and its auxiliary contact did not close
within 1 s. Check in this order:

1. Overload relay F4 in panel CP2: tripped? Press its blue reset. If it trips again, the belt is
   overloaded or the gearbox is tight; do not keep resetting.
2. KM4 coil: 24 V at A1/A2 while the run output %QX0.3 is on? If yes and KM4 does not pull in,
   replace KM4 (spare on the shelf in CP2).
3. Feedback wire from KM4 13/14 to %IX1.3.
