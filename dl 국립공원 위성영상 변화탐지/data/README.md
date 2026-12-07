# 데이터 (저장소에 포함하지 않음)

원본 영상과 라벨은 각 제공처의 이용 조건 때문에 올리지 않았습니다. 직접 준비한 뒤 아래처럼 두면 됩니다.

```
data/
  knps_v3_colab.zip        해외 주 데이터 (A/, B/, label_new_building/, label_tree_removal/, manifest.csv)
  korean_v4.zip            한국 합성 벌목 + 계절 무변화 crop
  korean_trap_v4.zip       함정 쌍 crop
  korean_sample/           합성에 쓰는 한국 무변화 원본 영상
```

라벨 값: 0 변화 없음, 1 증축, 2 벌목, 255 무시, 3 확실한 음성
