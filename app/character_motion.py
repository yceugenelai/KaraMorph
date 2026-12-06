"""Optional character preprocessing; runs only in the model worker process."""
from pathlib import Path
import logging
import uuid

FILES = ('anime_detector.onnx', 'selfie.onnx', 'anime.onnx',
         'pose_landmarker_lite.task', 'ssd_mobilenet_v2_float16.tflite')


def prepare(image, model_dir, cache, key, options):
    """Return character mask/pose assets or None to retain depth-based motion."""
    import cv2
    import numpy as np
    import onnxruntime as ort
    import mediapipe as mp
    from mediapipe.tasks import python
    from mediapipe.tasks.python import vision
    from PIL import Image

    model_dir, cache = Path(model_dir), Path(cache)
    def save_image(array, path):
        temporary = path.with_name(f'{path.name}.{uuid.uuid4().hex}.tmp')
        try:
            Image.fromarray(array).save(temporary, format='PNG')
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    rgb = np.asarray(image.convert('RGB'))
    h, w = rgb.shape[:2]
    scale = min(1, 900 / max(w, h))
    if scale < 1:
        rgb = cv2.resize(rgb, None, fx=scale, fy=scale)
    h, w = rgb.shape[:2]

    def letterbox(array, size, fill):
        ih, iw = array.shape[:2]
        ratio = min(size / iw, size / ih)
        nw, nh = max(1, round(iw * ratio)), max(1, round(ih * ratio))
        dx, dy = (size - nw) // 2, (size - nh) // 2
        padded = np.full((size, size, 3), fill, dtype=np.uint8)
        padded[dy:dy + nh, dx:dx + nw] = cv2.resize(array, (nw, nh))
        return padded, ratio, dx, dy, nw, nh

    session_options = ort.SessionOptions()
    session_options.intra_op_num_threads = 4
    def session(name):
        return ort.InferenceSession(str(model_dir / name), sess_options=session_options,
                                    providers=['CPUExecutionProvider'])
    detector = session('anime_detector.onnx')
    data, ratio, dx, dy, _, _ = letterbox(rgb, 640, 114)
    tensor = np.ascontiguousarray(data.transpose(2, 0, 1)[None], dtype=np.float32) / 255
    output = np.squeeze(detector.run(None, {detector.get_inputs()[0].name: tensor})[0])
    output = output.T if output.shape[0] == 5 else output
    boxes, scores = [], []
    for cx, cy, bw, bh, score in output[output[:, 4] >= .35]:
        x1, y1 = max(0, (cx-bw/2-dx)/ratio), max(0, (cy-bh/2-dy)/ratio)
        x2, y2 = min(w, (cx+bw/2-dx)/ratio), min(h, (cy+bh/2-dy)/ratio)
        if x2-x1 >= 4 and y2-y1 >= 4:
            boxes.append([float(x1), float(y1), float(x2-x1), float(y2-y1)])
            scores.append(float(score))
    chosen = cv2.dnn.NMSBoxes(boxes, scores, .35, .45) if boxes else []
    anime_boxes = [[round(boxes[i][0]), round(boxes[i][1]),
                    round(boxes[i][0]+boxes[i][2]), round(boxes[i][1]+boxes[i][3])]
                   for i in np.asarray(chosen).reshape(-1).tolist()]
    opts = vision.ObjectDetectorOptions(base_options=python.BaseOptions(
        model_asset_path=str(model_dir / 'ssd_mobilenet_v2_float16.tflite')),
        running_mode=vision.RunningMode.IMAGE, score_threshold=.35,
        category_allowlist=['person'], max_results=100)
    with vision.ObjectDetector.create_from_options(opts) as ssd:
        found = ssd.detect(mp.Image(image_format=mp.ImageFormat.SRGB,
                                    data=np.ascontiguousarray(rgb))).detections
    ssd_boxes = []
    for item in found:
        b = item.bounding_box
        ssd_boxes.append([max(0,b.origin_x),max(0,b.origin_y),
                          min(w,b.origin_x+b.width),min(h,b.origin_y+b.height)])

    def iou(a, b):
        intersection = max(0,min(a[2],b[2])-max(a[0],b[0])) * max(0,min(a[3],b[3])-max(a[1],b[1]))
        area = lambda q: max(0,q[2]-q[0])*max(0,q[3]-q[1])
        return intersection/max(1,area(a)+area(b)-intersection)
    pairs = sorted([(iou(a,b),i,j) for i,a in enumerate(anime_boxes)
                    for j,b in enumerate(ssd_boxes)], reverse=True)
    used_a, used_s, boxes = set(), set(), []
    for overlap, i, j in pairs:
        if overlap < .5:
            break
        if i not in used_a and j not in used_s:
            used_a.add(i); used_s.add(j); boxes.append(ssd_boxes[j])
    boxes += [b for i,b in enumerate(anime_boxes) if i not in used_a]
    boxes += [b for i,b in enumerate(ssd_boxes) if i not in used_s]
    boxes = [b for b in boxes if b[2]-b[0] >= 4 and b[3]-b[1] >= 4][:8]
    if not boxes:
        return None
    selfie = session('selfie.onnx')
    anime = None
    masks = []
    for x1,y1,x2,y2 in boxes:
        mx,my = round((x2-x1)*.05),round((y2-y1)*.05)
        ax,ay,bx,by=max(0,x1-mx),max(0,y1-my),min(w,x2+mx),min(h,y2+my)
        crop=rgb[ay:by,ax:bx];ch,cw=crop.shape[:2]
        tensor=np.ascontiguousarray(cv2.resize(crop,(256,256)).transpose(2,0,1)[None],dtype=np.float32)/255
        result=np.squeeze(selfie.run(None,{selfie.get_inputs()[0].name:tensor})[0])
        local=np.clip(cv2.resize(result,(cw,ch)),0,1)
        mask=np.zeros((h,w),np.float32);mask[ay:by,ax:bx]=local
        mask[:y1]=0;mask[y2:]=0;mask[:,:x1]=0;mask[:,x2:]=0
        if (mask>.5).sum()/max(1,(x2-x1)*(y2-y1)) < .03:
            if anime is None:
                anime=session('anime.onnx')
            padded,_,px,py,nw,nh=letterbox(crop,1024,0)
            tensor=np.ascontiguousarray(padded.transpose(2,0,1)[None],dtype=np.float32)/255
            result=np.squeeze(anime.run(None,{anime.get_inputs()[0].name:tensor})[0])[py:py+nh,px:px+nw]
            mask[:]=0;mask[ay:by,ax:bx]=np.clip(cv2.resize(result,(cw,ch)),0,1)
            mask[:y1]=0;mask[y2:]=0;mask[:,:x1]=0;mask[:,x2:]=0
        masks.append(mask)
    union=np.maximum.reduce(masks)
    coverage=float((union>.5).mean())
    if not options['minimum']/100 <= coverage <= options['maximum']/100:
        return None
    # A whole-mask result uses the existing renderer; poses are stored separately.
    expansion=round(options['person_expand']*w/1920)
    binary=np.uint8(union>.5)
    if expansion:
        binary=cv2.dilate(binary,np.ones((2*expansion+1,2*expansion+1),np.uint8))
    coverage=float(binary.mean())
    if not options['minimum']/100 <= coverage <= options['maximum']/100:
        return None
    maskfile=cache/f'{key}.png'
    save_image(binary*255, maskfile)
    points=[]
    pose_people=[]
    try:
        pose_opts=vision.PoseLandmarkerOptions(base_options=python.BaseOptions(
            model_asset_path=str(model_dir/'pose_landmarker_lite.task')),
            running_mode=vision.RunningMode.IMAGE,num_poses=1,
            min_pose_detection_confidence=.4,min_pose_presence_confidence=.4)
        with vision.PoseLandmarker.create_from_options(pose_opts) as pose:
            for (x1,y1,x2,y2), mask in zip(boxes,masks):
                mx,my=round((x2-x1)*.15),round((y2-y1)*.15)
                ax,ay,bx,by=max(0,x1-mx),max(0,y1-my),min(w,x2+mx),min(h,y2+my)
                result=pose.detect(mp.Image(image_format=mp.ImageFormat.SRGB,
                                            data=np.ascontiguousarray(rgb[ay:by,ax:bx])))
                controls=[]
                if not result.pose_landmarks:
                    pose_people.append(controls)
                    continue
                for idx,factor,phase in [(0,1.,0.),(15,.65,1.),(16,.65,2.)]:
                    p=result.pose_landmarks[0][idx]
                    x,y=ax+p.x*(bx-ax),ay+p.y*(by-ay)
                    if (p.visibility or 0) >= .5 and 0<=x<w and 0<=y<h and mask[int(y),int(x)]>.15:
                        controls.append([float(x/w),float(y/h),factor,phase])
                pose_people.append(controls)
                points.extend(controls)
    except Exception:
        logging.exception('Character pose failed; using whole-mask motion')
        points=[]
    metadata = {'mask':str(maskfile),'method':'character_pose' if points else 'character',
                'pose_points':points,'coverage':coverage,'in_range':True,'motion_factor':1.0}
    if points:
        pose_mask = np.maximum.reduce([mask for mask, controls in zip(masks, pose_people) if controls])
        pose_binary = np.uint8(pose_mask > .5)
        fallback_masks = [mask for mask, controls in zip(masks, pose_people) if not controls]
        fallback_masks += masks[len(pose_people):]
        if expansion:
            kernel=np.ones((2*expansion+1,2*expansion+1),np.uint8)
            pose_binary=cv2.dilate(pose_binary,kernel)
        if fallback_masks:
            fallback_binary=np.uint8(np.maximum.reduce(fallback_masks) > .5)
            if expansion:
                fallback_binary=cv2.dilate(fallback_binary,kernel)
            # Give the warped pose layer priority where masks overlap.
            fallback_binary[pose_binary > 0] = 0
            if fallback_binary.any():
                fallback_file=cache/f'{key}.pose-fallback.png'
                save_image(fallback_binary*255, fallback_file)
                metadata['pose_fallback_mask']=str(fallback_file)
        # Remove the original person before compositing the locally warped layer.
        # A single still cannot reveal the true hidden background: inpainting is approximate.
        hole=cv2.dilate(pose_binary,np.ones((5,5),np.uint8),iterations=1)
        background=cv2.inpaint(rgb,hole,3,cv2.INPAINT_TELEA)
        alpha=cv2.GaussianBlur(pose_binary*255,(3,3),.6)
        foreground=np.dstack((rgb,alpha))
        background_file=cache/f'{key}.pose-background.png'
        foreground_file=cache/f'{key}.pose-foreground.png'
        save_image(background, background_file)
        save_image(foreground, foreground_file)
        metadata.update(pose_background=str(background_file),pose_foreground=str(foreground_file))
    return metadata
