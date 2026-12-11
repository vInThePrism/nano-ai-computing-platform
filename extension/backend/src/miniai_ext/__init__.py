"""Extensions beyond the five steps: the "day of five incidents" story.

Builds on the main ``miniai`` package and never changes it:

* lab/          scheduling lab: 4x8 H800 KWOK nodes, two tenants, story scenarios
* workloads.py  multi-pod TrainingJob -> Kueue objects (gang, TAS rack, DRA, RDMA)
* training.py   /api/v1/training-jobs router (diagnose, timeline, fake DCGM)
* controller/   GPUTask CRD controller, Python (kopf) twin of extension/controllers/go-gputask
* app.py        the main FastAPI app plus the training-jobs router
"""
