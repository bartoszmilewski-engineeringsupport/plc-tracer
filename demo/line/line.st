(* Demo line: five belt conveyors C1..C5 carry totes to a palletiser.

   Written for PLC Tracer (MIT). The zone logic follows the conveyor program of
   QNX-PLC (same author): latched faults acknowledged by START, jam and motor
   feedback timers, no automatic start after a stop or a fault.

   Material flows C1 -> C2 -> C3 -> C4 -> C5 -> palletiser.
   A zone is available only while the zone after it is available, so a fault
   downstream stops everything upstream of it. A zone with a tote at its end eye
   waits (belt off, no fault) while the next zone is not running. *)

FUNCTION_BLOCK FB_Zone
VAR_INPUT
    LineRun       : BOOL;   (* the line is in RUN *)
    Permit        : BOOL;   (* zone-specific permissive, e.g. air pressure *)
    NextAvailable : BOOL;   (* the zone after this one can run *)
    NextRunning   : BOOL;   (* the zone after this one is moving and can take a tote *)
    MotorFb       : BOOL;   (* motor contactor feedback *)
    EyeBlocked    : BOOL;   (* end-of-zone photo-eye sees a tote *)
    Ack           : BOOL;   (* fault acknowledge, START pressed *)
END_VAR
VAR_OUTPUT
    Available : BOOL;       (* zone may run: line in RUN, no fault, permit, next available *)
    Run       : BOOL;       (* motor run command *)
    Running   : BOOL;       (* run command and motor feedback *)
    Waiting   : BOOL;       (* tote at the end eye, next zone not running: normal wait *)
    Fault     : BOOL;       (* latched zone fault *)
    FaultCode : INT;        (* 0 none, 1 no motor feedback, 2 jam at the end eye *)
END_VAR
VAR
    FbTimer  : TON := (PT := T#1S);   (* run command but no motor feedback *)
    JamTimer : TON := (PT := T#8S);   (* end eye blocked while the belt moves *)
END_VAR

    Available := LineRun AND Permit AND NextAvailable AND NOT Fault;
    Waiting := EyeBlocked AND NOT NextRunning;
    Run := Available AND NOT Waiting;
    Running := Run AND MotorFb;

    FbTimer(IN := Run AND NOT MotorFb);
    JamTimer(IN := EyeBlocked AND Running);

    IF FbTimer.Q THEN
        Fault := TRUE;
        FaultCode := 1;
    ELSIF JamTimer.Q THEN
        Fault := TRUE;
        FaultCode := 2;
    ELSIF Ack THEN
        Fault := FALSE;
        FaultCode := 0;
    END_IF;
END_FUNCTION_BLOCK


(* Scales a raw analog value to engineering units. Everything is INT and the
   product is not range-checked: raw counts up to 16383 fit, but an analog card
   reports 32767 for over range or a broken wire, and 32767 * 2 does not fit an
   INT. The PLC then flags a runtime error on this line. *)
FUNCTION_BLOCK FB_Scale
VAR_INPUT
    Raw  : INT;     (* counts from the analog card *)
    Gain : INT;     (* units per count *)
END_VAR
VAR_OUTPUT
    Out : INT;
END_VAR
    Out := Raw * Gain;
END_FUNCTION_BLOCK


PROGRAM Line
VAR
    (* operator station *)
    StartPb     AT %IX0.0 : BOOL;   (* START push button, normally open *)
    StopPb      AT %IX0.1 : BOOL;   (* STOP push button, normally closed: TRUE = not pressed *)
    SafetyOk    AT %IX0.2 : BOOL;   (* safety relay K1 output: e-stops and guard door healthy *)
    Es1Ok       AT %IX0.3 : BOOL;   (* e-stop ES1 at the operator station, diagnostic contact *)
    Es2Ok       AT %IX0.4 : BOOL;   (* e-stop ES2 at the palletiser, diagnostic contact *)
    DoorClosed  AT %IX0.5 : BOOL;   (* guard door at the C3 transfer, diagnostic contact *)
    AirOk       AT %IX0.6 : BOOL;   (* air pressure switch PS1, pusher at C3 *)
    PalletReady AT %IX0.7 : BOOL;   (* palletiser ready to take a tote *)

    (* motor feedback *)
    M1Fb AT %IX1.0 : BOOL;   (* M1 contactor feedback *)
    M2Fb AT %IX1.1 : BOOL;   (* M2 contactor feedback *)
    M3Fb AT %IX1.2 : BOOL;   (* M3 contactor feedback *)
    M4Fb AT %IX1.3 : BOOL;   (* M4 contactor feedback *)
    M5Fb AT %IX1.4 : BOOL;   (* M5 contactor feedback *)

    (* end-of-zone photo-eyes, TRUE = blocked *)
    PE1 AT %IX2.0 : BOOL;    (* photo-eye at the end of C1 *)
    PE2 AT %IX2.1 : BOOL;    (* photo-eye at the end of C2 *)
    PE3 AT %IX2.2 : BOOL;    (* photo-eye at the end of C3 *)
    PE4 AT %IX2.3 : BOOL;    (* photo-eye at the end of C4 *)
    PE5 AT %IX2.4 : BOOL;    (* photo-eye at the end of C5, palletiser infeed *)

    (* outputs *)
    M1Run AT %QX0.0 : BOOL;  (* M1 contactor, C1 belt *)
    M2Run AT %QX0.1 : BOOL;  (* M2 contactor, C2 belt *)
    M3Run AT %QX0.2 : BOOL;  (* M3 contactor, C3 belt *)
    M4Run AT %QX0.3 : BOOL;  (* M4 contactor, C4 belt *)
    M5Run AT %QX0.4 : BOOL;  (* M5 contactor, C5 belt *)
    LampRun   AT %QX1.0 : BOOL;  (* green lamp: line running *)
    LampFault AT %QX1.1 : BOOL;  (* red lamp: fault or safety open *)

    (* analog *)
    PalletLoadRaw AT %IW4 : INT;  (* load cell LC1 under the pallet, counts; 32767 = over range *)

    (* internal *)
    StartEdge : R_TRIG;      (* START pressed this scan *)
    LineRun   : BOOL;        (* line in RUN mode *)
    AnyFault  : BOOL;        (* any zone has a latched fault *)
    C1 : FB_Zone;            (* infeed conveyor *)
    C2 : FB_Zone;            (* conveyor 2 *)
    C3 : FB_Zone;            (* transfer conveyor with pusher *)
    C4 : FB_Zone;            (* conveyor 4 *)
    C5 : FB_Zone;            (* palletiser infeed conveyor *)
    LoadScale  : FB_Scale;   (* load cell counts to kg *)
    PalletLoad : INT;        (* load on the pallet, kg (for the HMI) *)
END_VAR

    StartEdge(CLK := StartPb);
    AnyFault := C1.Fault OR C2.Fault OR C3.Fault OR C4.Fault OR C5.Fault;

    (* RUN mode: START with no fault latched; STOP or the safety circuit ends it.
       A zone fault stops that zone and the zones upstream of it, not the line:
       the zones after it run on and empty. START acknowledges the fault. *)
    IF NOT SafetyOk OR NOT StopPb THEN
        LineRun := FALSE;
    ELSIF StartEdge.Q AND NOT AnyFault THEN
        LineRun := TRUE;
    END_IF;

    (* Zones from the palletiser back to the infeed, so each one sees this
       scan's state of the zone after it. *)
    C5(LineRun := LineRun, Permit := TRUE, NextAvailable := TRUE, NextRunning := PalletReady,
       MotorFb := M5Fb, EyeBlocked := PE5, Ack := StartEdge.Q);
    C4(LineRun := LineRun, Permit := TRUE, NextAvailable := C5.Available, NextRunning := C5.Running,
       MotorFb := M4Fb, EyeBlocked := PE4, Ack := StartEdge.Q);
    C3(LineRun := LineRun, Permit := AirOk, NextAvailable := C4.Available, NextRunning := C4.Running,
       MotorFb := M3Fb, EyeBlocked := PE3, Ack := StartEdge.Q);
    C2(LineRun := LineRun, Permit := TRUE, NextAvailable := C3.Available, NextRunning := C3.Running,
       MotorFb := M2Fb, EyeBlocked := PE2, Ack := StartEdge.Q);
    C1(LineRun := LineRun, Permit := TRUE, NextAvailable := C2.Available, NextRunning := C2.Running,
       MotorFb := M1Fb, EyeBlocked := PE1, Ack := StartEdge.Q);

    M1Run := C1.Run;
    M2Run := C2.Run;
    M3Run := C3.Run;
    M4Run := C4.Run;
    M5Run := C5.Run;

    LampRun := LineRun;
    LampFault := AnyFault OR NOT SafetyOk;

    LoadScale(Raw := PalletLoadRaw, Gain := 2);
    PalletLoad := LoadScale.Out;
END_PROGRAM
