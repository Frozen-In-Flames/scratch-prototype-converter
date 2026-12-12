// Generated stage globals initializer.
using UnityEngine;

public class ScratchStage : MonoBehaviour
{
    void Awake()
    {
        ScratchBus.TimerStart = Time.time;
        ScratchBus.Globals["varScore"] = new ScratchValue(0.0f); // score
        ScratchBus.Globals["varSpeed"] = new ScratchValue(4.0f); // speed
        ScratchBus.GlobalLists["listLog"] = new System.Collections.Generic.List<ScratchValue>(); // log
    }
}
