/*
Copyright 2026.

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
*/

package controller

import (
	"context"
	"fmt"
	"strconv"

	batchv1 "k8s.io/api/batch/v1"
	corev1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	"k8s.io/apimachinery/pkg/api/meta"
	"k8s.io/apimachinery/pkg/api/resource"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/types"
	"k8s.io/client-go/tools/events"
	"k8s.io/utils/ptr"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/controller/controllerutil"
	"sigs.k8s.io/controller-runtime/pkg/handler"
	logf "sigs.k8s.io/controller-runtime/pkg/log"
	"sigs.k8s.io/controller-runtime/pkg/reconcile"

	miniaiv1alpha1 "github.com/vInThePrism/nano-ai-computing-platform/controllers/go-gputask/api/v1alpha1"
)

const (
	gpuResource           corev1.ResourceName = "nvidia.com/gpu"
	labelManagedBy                            = "app.kubernetes.io/managed-by"
	managerName                               = "gputask-controller"
	labelTask                                 = "miniai.io/gputask"
	labelKueueQueue                           = "kueue.x-k8s.io/queue-name"
	annotationTASRequired                     = "kueue.x-k8s.io/podset-required-topology"
	annotationDuration                        = "miniai.io/duration"
	hostnameLabel                             = "kubernetes.io/hostname"

	condAdmitted = "Admitted"
	condFinished = "Finished"
)

// GPUTaskReconciler turns a GPUTask into a batch/v1 Job it owns, and mirrors
// the Job/Pod state back into GPUTask.status. Level-triggered: every call looks
// at the whole current state and converges, so missed events are harmless.
type GPUTaskReconciler struct {
	client.Client
	Scheme *runtime.Scheme
	// Simulate adds the KWOK toleration so pods land on the fake GPU nodes.
	Simulate bool
	// Recorder writes Kubernetes Events on phase changes (events.k8s.io/v1), so
	// `kubectl describe gputask` and the event pipeline show what happened
	// without reading controller logs. Optional: nil disables events.
	Recorder events.EventRecorder
}

// +kubebuilder:rbac:groups=miniai.io,resources=gputasks,verbs=get;list;watch;create;update;patch;delete
// +kubebuilder:rbac:groups=miniai.io,resources=gputasks/status,verbs=get;update;patch
// +kubebuilder:rbac:groups=miniai.io,resources=gputasks/finalizers,verbs=update
// +kubebuilder:rbac:groups=batch,resources=jobs,verbs=get;list;watch;create;update;patch;delete
// +kubebuilder:rbac:groups="",resources=pods,verbs=get;list;watch
// +kubebuilder:rbac:groups=events.k8s.io,resources=events,verbs=create;patch

func (r *GPUTaskReconciler) Reconcile(ctx context.Context, req ctrl.Request) (ctrl.Result, error) {
	log := logf.FromContext(ctx)

	var task miniaiv1alpha1.GPUTask
	if err := r.Get(ctx, req.NamespacedName, &task); err != nil {
		// Deleted: the owned Job is garbage-collected through its ownerReference,
		// so "delete the GPUTask" is how a task is canceled. Nothing to do here.
		return ctrl.Result{}, client.IgnoreNotFound(err)
	}

	// 1. Ensure the owned Job exists (create-only: the spec is immutable).
	var job batchv1.Job
	err := r.Get(ctx, types.NamespacedName{Namespace: task.Namespace, Name: jobName(&task)}, &job)
	if apierrors.IsNotFound(err) {
		desired := r.buildJob(&task)
		if err := controllerutil.SetControllerReference(&task, desired, r.Scheme); err != nil {
			return ctrl.Result{}, err
		}
		if err := r.Create(ctx, desired); err != nil && !apierrors.IsAlreadyExists(err) {
			return ctrl.Result{}, err
		}
		log.Info("Created Job", "name", desired.Name)
		r.event(&task, desired, corev1.EventTypeNormal, "JobCreated", "Create",
			"created Job %s (%d GPU, queue %q)", desired.Name, task.Spec.GPUs, task.Spec.QueueName)
		job = *desired
	} else if err != nil {
		return ctrl.Result{}, err
	}

	// 2. Observe its pod.
	var pods corev1.PodList
	if err := r.List(ctx, &pods, client.InNamespace(task.Namespace),
		client.MatchingLabels{labelTask: task.Name}); err != nil {
		return ctrl.Result{}, err
	}

	// 3. Write status only if it changed (avoids hot loops and conflicts).
	newStatus := deriveStatus(&task, &job, pods.Items)
	if equalStatus(task.Status, newStatus) {
		return ctrl.Result{}, nil
	}
	oldPhase := task.Status.Phase
	task.Status = newStatus
	if err := r.Status().Update(ctx, &task); err != nil {
		if apierrors.IsConflict(err) {
			return ctrl.Result{Requeue: true}, nil // someone else wrote first; retry
		}
		return ctrl.Result{}, err
	}
	if newStatus.Phase != oldPhase {
		r.phaseEvent(&task, &job, oldPhase)
	}
	return ctrl.Result{}, nil
}

// phaseEvent records one Event per phase transition (only after the status
// write succeeded, so a conflict retry does not emit duplicates).
func (r *GPUTaskReconciler) phaseEvent(t *miniaiv1alpha1.GPUTask, job *batchv1.Job, from miniaiv1alpha1.GPUTaskPhase) {
	typ, reason := corev1.EventTypeNormal, string(t.Status.Phase)
	note := fmt.Sprintf("%s -> %s", orNew(from), t.Status.Phase)
	switch t.Status.Phase {
	case miniaiv1alpha1.PhaseRunning:
		note += " on node " + t.Status.Node
	case miniaiv1alpha1.PhaseFailed:
		typ = corev1.EventTypeWarning
		note += ": " + t.Status.Reason
	case miniaiv1alpha1.PhaseQueued:
		note += ": " + t.Status.Reason
	}
	r.event(t, job, typ, reason, "Reconcile", "%s", note)
}

func orNew(p miniaiv1alpha1.GPUTaskPhase) string {
	if p == "" {
		return "New"
	}
	return string(p)
}

func (r *GPUTaskReconciler) event(t *miniaiv1alpha1.GPUTask, related runtime.Object, typ, reason, action, note string, args ...any) {
	if r.Recorder != nil {
		r.Recorder.Eventf(t, related, typ, reason, action, note, args...)
	}
}

func jobName(t *miniaiv1alpha1.GPUTask) string { return "gputask-" + t.Name }

func (r *GPUTaskReconciler) buildJob(t *miniaiv1alpha1.GPUTask) *batchv1.Job {
	labels := map[string]string{labelManagedBy: managerName, labelTask: t.Name}
	podAnnotations := map[string]string{}
	if t.Spec.DurationSeconds != nil {
		podAnnotations[annotationDuration] = fmt.Sprintf("%ds", *t.Spec.DurationSeconds)
	}
	suspend := false
	if t.Spec.QueueName != "" {
		labels[labelKueueQueue] = t.Spec.QueueName
		podAnnotations[annotationTASRequired] = hostnameLabel
		suspend = true // Kueue un-suspends on admission
	}
	gpus := resource.MustParse(strconv.Itoa(int(t.Spec.GPUs)))
	pod := corev1.PodSpec{
		RestartPolicy: corev1.RestartPolicyNever,
		Containers: []corev1.Container{{
			Name:    "main",
			Image:   t.Spec.Image,
			Command: []string{"sh", "-c", "echo simulated GPU task; sleep infinity"},
			Resources: corev1.ResourceRequirements{
				Limits: corev1.ResourceList{gpuResource: gpus},
			},
		}},
	}
	if r.Simulate {
		pod.Tolerations = []corev1.Toleration{{
			Key: "kwok.x-k8s.io/node", Operator: corev1.TolerationOpExists,
			Effect: corev1.TaintEffectNoSchedule,
		}}
	}
	return &batchv1.Job{
		ObjectMeta: metav1.ObjectMeta{
			Name: jobName(t), Namespace: t.Namespace, Labels: labels,
		},
		Spec: batchv1.JobSpec{
			Suspend:                 ptr.To(suspend),
			BackoffLimit:            ptr.To[int32](0),
			TTLSecondsAfterFinished: ptr.To[int32](86400),
			Template: corev1.PodTemplateSpec{
				ObjectMeta: metav1.ObjectMeta{Labels: labels, Annotations: podAnnotations},
				Spec:       pod,
			},
		},
	}
}

// deriveStatus is a pure function of (task, job, pods) so it is unit-testable.
// Same mapping as the platform's Python backend (miniai/k8s/objects.py).
func deriveStatus(t *miniaiv1alpha1.GPUTask, job *batchv1.Job, pods []corev1.Pod) miniaiv1alpha1.GPUTaskStatus {
	st := miniaiv1alpha1.GPUTaskStatus{
		JobName:            job.Name,
		ObservedGeneration: t.Generation,
		Conditions:         append([]metav1.Condition(nil), t.Status.Conditions...),
		StartTime:          job.Status.StartTime,
	}
	var pod *corev1.Pod
	for i := range pods {
		if pod == nil || pods[i].CreationTimestamp.After(pod.CreationTimestamp.Time) {
			pod = &pods[i]
		}
	}
	if pod != nil {
		st.Node = pod.Spec.NodeName
	}
	setCond := func(typ string, s metav1.ConditionStatus, reason, msg string) {
		meta.SetStatusCondition(&st.Conditions, metav1.Condition{
			Type: typ, Status: s, Reason: reason, Message: msg, ObservedGeneration: t.Generation,
		})
	}

	for _, c := range job.Status.Conditions {
		if c.Status != corev1.ConditionTrue {
			continue
		}
		switch c.Type {
		case batchv1.JobComplete:
			st.Phase, st.CompletionTime, st.Reason = miniaiv1alpha1.PhaseCompleted, job.Status.CompletionTime, ""
			setCond(condFinished, metav1.ConditionTrue, "Completed", "job completed")
			return st
		case batchv1.JobFailed:
			st.Phase, st.Reason = miniaiv1alpha1.PhaseFailed, c.Reason+": "+c.Message
			st.CompletionTime = &c.LastTransitionTime
			setCond(condFinished, metav1.ConditionTrue, "Failed", st.Reason)
			return st
		}
	}
	setCond(condFinished, metav1.ConditionFalse, "NotFinished", "")

	switch {
	case ptr.Deref(job.Spec.Suspend, false):
		st.Phase, st.Node = miniaiv1alpha1.PhaseQueued, ""
		st.Reason = "suspended: waiting for Kueue to admit the workload"
		setCond(condAdmitted, metav1.ConditionFalse, "Suspended", st.Reason)
	case pod != nil && pod.Spec.NodeName != "" && pod.Status.Phase == corev1.PodRunning:
		st.Phase, st.Reason = miniaiv1alpha1.PhaseRunning, ""
		setCond(condAdmitted, metav1.ConditionTrue, "Running", "pod is running on "+pod.Spec.NodeName)
	default:
		st.Phase, st.Node = miniaiv1alpha1.PhaseQueued, ""
		st.Reason = "Pending: waiting for the pod to be created"
		if pod != nil {
			for _, c := range pod.Status.Conditions {
				if c.Type == corev1.PodScheduled && c.Status == corev1.ConditionFalse {
					st.Reason = "Pending (kube-scheduler): " + c.Message
				}
			}
		}
		setCond(condAdmitted, metav1.ConditionTrue, "Admitted", "job is not suspended")
	}
	return st
}

func equalStatus(a, b miniaiv1alpha1.GPUTaskStatus) bool {
	if a.Phase != b.Phase || a.Node != b.Node || a.Reason != b.Reason || a.JobName != b.JobName ||
		a.ObservedGeneration != b.ObservedGeneration || len(a.Conditions) != len(b.Conditions) {
		return false
	}
	for _, c := range b.Conditions {
		old := meta.FindStatusCondition(a.Conditions, c.Type)
		if old == nil || old.Status != c.Status || old.Reason != c.Reason || old.Message != c.Message {
			return false
		}
	}
	return !(a.CompletionTime == nil) == !(b.CompletionTime == nil)
}

// SetupWithManager: reconcile on GPUTask changes, on changes to owned Jobs, and
// on Pod changes (binding to a node does not change the Job object itself).
func (r *GPUTaskReconciler) SetupWithManager(mgr ctrl.Manager) error {
	podToTask := handler.EnqueueRequestsFromMapFunc(func(_ context.Context, o client.Object) []reconcile.Request {
		name, ok := o.GetLabels()[labelTask]
		if !ok {
			return nil
		}
		return []reconcile.Request{{NamespacedName: types.NamespacedName{Namespace: o.GetNamespace(), Name: name}}}
	})
	return ctrl.NewControllerManagedBy(mgr).
		For(&miniaiv1alpha1.GPUTask{}).
		Owns(&batchv1.Job{}).
		Watches(&corev1.Pod{}, podToTask).
		Named("gputask").
		Complete(r)
}
