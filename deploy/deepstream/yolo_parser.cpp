#include "nvdsinfer_custom_impl.h"
#include <algorithm>
#include <cmath>
#include <cstring>

extern "C" bool NvDsInferParseCustomYolo(
    const std::vector<NvDsInferLayerInfo> &layers,
    const NvDsInferNetworkInfo &network,
    const NvDsInferParseDetectionParams &params,
    std::vector<NvDsInferObjectDetectionInfo> &objects)
{
    auto layer = std::find_if(layers.begin(), layers.end(), [](const auto &info) {
        return info.layerName && std::strcmp(info.layerName, "output0") == 0;
    });
    if (layer == layers.end() || layer->dataType != FLOAT || !layer->buffer)
        return false;
    const auto &dims = layer->inferDims;
    if (dims.numDims != 2 || dims.d[0] != 300 || dims.d[1] != 6)
        return false;
    const auto *data = static_cast<const float *>(layer->buffer);
    for (int i = 0; i < dims.d[0]; ++i) {
        const float *row = data + i * 6;
        if (!std::all_of(row, row + 6, [](float x) { return std::isfinite(x); }))
            continue;
        const float score = row[4], label = row[5];
        if (label < 0 || label >= params.numClassesConfigured || std::floor(label) != label
                || score < 0 || score > 1)
            continue;
        const unsigned int classId = static_cast<unsigned int>(label);
        if (classId >= params.perClassPreclusterThreshold.size()) return false;
        if (score < params.perClassPreclusterThreshold[classId]) continue;
        const float left = std::clamp(row[0], 0.0f, float(network.width));
        const float top = std::clamp(row[1], 0.0f, float(network.height));
        const float right = std::clamp(row[2], 0.0f, float(network.width));
        const float bottom = std::clamp(row[3], 0.0f, float(network.height));
        if (right <= left || bottom <= top) continue;
        NvDsInferObjectDetectionInfo object{};
        object.classId = classId;
        object.left = left;
        object.top = top;
        object.width = right - left;
        object.height = bottom - top;
        object.detectionConfidence = score;
        objects.push_back(object);
    }
    return true;
}

CHECK_CUSTOM_PARSE_FUNC_PROTOTYPE(NvDsInferParseCustomYolo);
