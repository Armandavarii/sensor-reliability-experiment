package main

import (
    "encoding/json"
    "fmt"
    "math"
    "sort"

    "github.com/hyperledger/fabric-contract-api-go/contractapi"
)

const configKey = "config:reliability"

type SmartContract struct{ contractapi.Contract }
type ReliabilityConfig struct {
    Alpha float64 `json:"alpha"`
    H     float64 `json:"h"`
}
type Reading struct {
    SensorID  string  `json:"sensor_id"`
    Value     float64 `json:"value"`
    Timestamp string  `json:"time_stamp"`
}
type SensorState struct {
    SensorID                string  `json:"sensor_id"`
    LatestReading           float64 `json:"latest_reading"`
    Timestamp               string  `json:"time_stamp"`
    ReliabilityScore        float64 `json:"reliability_score"`
    StandardDeviation       float64 `json:"standard_deviation"`
    LastParticipationPeriod int     `json:"last_participation_period"`
}
type ConsensusState struct {
    ConsensusEstimate float64 `json:"consensus_estimate"`
    ConfidenceScore   float64 `json:"confidence_score"`
    Timestamp         string  `json:"time_stamp"`
    PeriodNumber      int     `json:"period_number"`
}
type ScoredReading struct {
    SensorID         string  `json:"sensor_id"`
    Value            float64 `json:"value"`
    Timestamp        string  `json:"time_stamp"`
    Residual         float64 `json:"residual"`
    PValue           float64 `json:"p_value"`
    ReliabilityScore float64 `json:"reliability_score"`
}
type BatchResult struct {
    PeriodNumber      int             `json:"period_number"`
    ConsensusEstimate float64         `json:"consensus_estimate"`
    ConfidenceScore   float64         `json:"confidence_score"`
    Count             int             `json:"count"`
    Readings          []ScoredReading `json:"readings"`
}
type weightedReading struct {
    Reading
    PreviousReliability float64
    StandardDeviation   float64
}

func sensorKey(id string) string     { return "sensor:" + id }
func consensusKey(period int) string { return fmt.Sprintf("consensus:%09d", period) }

// InitializeReliabilityConfig is called once before a run, making alpha and h immutable during an experiment.
func (s *SmartContract) InitializeReliabilityConfig(ctx contractapi.TransactionContextInterface, alpha, h float64) error {
    if alpha < 0 || alpha > 1 || h <= 0 || math.IsNaN(alpha) || math.IsNaN(h) {
        return fmt.Errorf("alpha must be in [0,1] and h must be positive")
    }
    existing, err := ctx.GetStub().GetState(configKey)
    if err != nil {
        return err
    }
    if existing != nil {
        return fmt.Errorf("reliability configuration already exists")
    }
    value, _ := json.Marshal(ReliabilityConfig{Alpha: alpha, H: h})
    return ctx.GetStub().PutState(configKey, value)
}

// RegisterSensor stores the fixed sigma_i and initializes R_i(0)=1.
func (s *SmartContract) RegisterSensor(ctx contractapi.TransactionContextInterface, sensorID string, standardDeviation float64) error {
    if sensorID == "" || standardDeviation <= 0 || math.IsNaN(standardDeviation) {
        return fmt.Errorf("sensor_id and a positive standard_deviation are required")
    }
    existing, err := ctx.GetStub().GetState(sensorKey(sensorID))
    if err != nil {
        return err
    }
    if existing != nil {
        return fmt.Errorf("sensor %s is already registered", sensorID)
    }
    value, _ := json.Marshal(SensorState{SensorID: sensorID, ReliabilityScore: 1, StandardDeviation: standardDeviation, LastParticipationPeriod: -1})
    return ctx.GetStub().PutState(sensorKey(sensorID), value)
}

func (s *SmartContract) ReadSensor(ctx contractapi.TransactionContextInterface, sensorID string) (*SensorState, error) {
    value, err := ctx.GetStub().GetState(sensorKey(sensorID))
    if err != nil {
        return nil, err
    }
    if value == nil {
        return nil, fmt.Errorf("sensor %s is not registered", sensorID)
    }
    state := new(SensorState)
    if err := json.Unmarshal(value, state); err != nil {
        return nil, err
    }
    return state, nil
}
func (s *SmartContract) ReadConsensus(ctx contractapi.TransactionContextInterface, period int) (*ConsensusState, error) {
    value, err := ctx.GetStub().GetState(consensusKey(period))
    if err != nil {
        return nil, err
    }
    if value == nil {
        return nil, fmt.Errorf("period %d does not exist", period)
    }
    state := new(ConsensusState)
    if err := json.Unmarshal(value, state); err != nil {
        return nil, err
    }
    return state, nil
}
func (s *SmartContract) config(ctx contractapi.TransactionContextInterface) (*ReliabilityConfig, error) {
    value, err := ctx.GetStub().GetState(configKey)
    if err != nil {
        return nil, err
    }
    if value == nil {
        return nil, fmt.Errorf("reliability configuration has not been initialized")
    }
    config := new(ReliabilityConfig)
    if err := json.Unmarshal(value, config); err != nil {
        return nil, err
    }
    return config, nil
}

// ProcessBatch implements the supplied weighted-median reliability algorithm. Absent sensors simply do not participate.
func (s *SmartContract) ProcessBatch(ctx contractapi.TransactionContextInterface, readingsJSON string, period int) (*BatchResult, error) {
    if period < 0 {
        return nil, fmt.Errorf("period must be non-negative")
    }
    config, err := s.config(ctx)
    if err != nil {
        return nil, err
    }
    if existing, err := ctx.GetStub().GetState(consensusKey(period)); err != nil {
        return nil, err
    } else if existing != nil {
        return nil, fmt.Errorf("period %d has already been processed", period)
    }
    var readings []Reading
    if err := json.Unmarshal([]byte(readingsJSON), &readings); err != nil || len(readings) == 0 {
        return nil, fmt.Errorf("a non-empty JSON readings array is required")
    }
    items, seen := make([]weightedReading, 0, len(readings)), map[string]bool{}
    for index, reading := range readings {
        if reading.SensorID == "" || reading.Timestamp == "" || math.IsNaN(reading.Value) || math.IsInf(reading.Value, 0) {
            return nil, fmt.Errorf("invalid reading at index %d", index)
        }
        if seen[reading.SensorID] {
            return nil, fmt.Errorf("duplicate sensor_id %s", reading.SensorID)
        }
        seen[reading.SensorID] = true
        state, err := s.ReadSensor(ctx, reading.SensorID)
        if err != nil {
            return nil, err
        }
        items = append(items, weightedReading{Reading: reading, PreviousReliability: state.ReliabilityScore, StandardDeviation: state.StandardDeviation})
    }
    sort.Slice(items, func(i, j int) bool {
        if items[i].Value == items[j].Value {
            return items[i].SensorID < items[j].SensorID
        }
        return items[i].Value < items[j].Value
    })
    total := 0.0
    for _, item := range items {
        total += item.PreviousReliability
    }
    if total <= 0 {
        return nil, fmt.Errorf("total prior reliability must be positive")
    }

    threshold, cumulative := total/2, 0.0
    consensus, consensusTimestamp := items[len(items)-1].Value, items[len(items)-1].Timestamp
    for _, item := range items {
        cumulative += item.PreviousReliability
        if cumulative >= threshold {
            consensus, consensusTimestamp = item.Value, item.Timestamp
            break
        }
    }

    scored, weightedReliability, weightSum, latestTimestamp := make([]ScoredReading, 0, len(items)), 0.0, 0.0, ""
    for _, item := range items {
        residual := item.Value - consensus
        z := math.Abs(residual) / item.StandardDeviation
        pValue := math.Erfc(z / math.Sqrt2)
        reliability := config.Alpha*item.PreviousReliability + (1-config.Alpha)*pValue
        weight := math.Exp(-(residual * residual) / (2 * config.H * config.H))
        weightedReliability += weight * reliability
        weightSum += weight
        value, _ := json.Marshal(SensorState{SensorID: item.SensorID, LatestReading: item.Value, Timestamp: item.Timestamp, ReliabilityScore: reliability, StandardDeviation: item.StandardDeviation, LastParticipationPeriod: period})
        if err := ctx.GetStub().PutState(sensorKey(item.SensorID), value); err != nil {
            return nil, err
        }
        scored = append(scored, ScoredReading{SensorID: item.SensorID, Value: item.Value, Timestamp: item.Timestamp, Residual: residual, PValue: pValue, ReliabilityScore: reliability})
        if item.Timestamp > latestTimestamp {
            latestTimestamp = item.Timestamp
        }
    }
    confidence := weightedReliability / weightSum
    value, _ := json.Marshal(ConsensusState{ConsensusEstimate: consensus, ConfidenceScore: confidence, Timestamp: consensusTimestamp, PeriodNumber: period})
    if err := ctx.GetStub().PutState(consensusKey(period), value); err != nil {
        return nil, err
    }
    result := BatchResult{PeriodNumber: period, ConsensusEstimate: consensus, ConfidenceScore: confidence, Count: len(items), Readings: scored}
    event, _ := json.Marshal(result)
    if err := ctx.GetStub().SetEvent("BatchProcessed", event); err != nil {
        return nil, err
    }
    return &result, nil
}

func main() {
    chaincode, err := contractapi.NewChaincode(&SmartContract{})
    if err != nil {
        panic(err)
    }
    if err := chaincode.Start(); err != nil {
        panic(err)
    }
}
