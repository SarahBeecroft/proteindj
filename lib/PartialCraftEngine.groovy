class PartialCraftEngine extends DesignEngine {

    PartialCraftEngine(Map params, boolean isBinderMode) {
        super(params, isBinderMode)
    }

    // The mode PartialCraft itself is run in, derived from the pipeline's design_mode.
    static String pcDesignMode(Object designMode) {
        return [partialcraft_motifscaff: 'partial', partialcraft_redesign: 'binder_redesign'][designMode?.toString()]
    }

    // The existing binder is always chain A, as in the other ProteinDJ modes; every other chain is target.
    static final String BINDER_CHAIN = 'A'

    // Translate a motifscaff_spec into PartialCraft's `positions` and `region_lengths`.
    // Keep tokens ('A10-50') name binder-chain residues held fixed; bare insert tokens ('5', '7-10')
    // set the length of the variable region at that point. PartialCraft keeps fixed segments in input
    // order, treats every range of `positions` as its own segment (so ranges that touch in the input
    // leave a region of length 0 that an insert can fill), and has one variable region before, between
    // and after them. Every residue a keep token leaves out is deleted, so a region with no insert
    // token is written as 0, not null (which PartialCraft reads as "keep the input length").
    // Returns [positions: String, regionLengths: List or null]; regionLengths is null when every region
    // keeps its input length.
    static Map resolveMotifscaffSpec(String spec, List<Integer> residues) {
        if (!residues) {
            throw new IllegalArgumentException("motifscaff_spec: no residues found for chain ${BINDER_CHAIN} in input_pdb. The existing binder must be chain A.")
        }
        def position = [:]
        residues.eachWithIndex { resNum, i -> position[resNum] = i }

        def segments = []   // each: [lo, hi, before] with before the insert token ahead of the segment
        def pending = null
        spec.split(',').collect { it.trim() }.each { token ->
            def keep = (token =~ /^([A-Za-z])(\d+)(?:-(\d+))?$/)
            if (keep.matches()) {
                if (keep.group(1) != BINDER_CHAIN) {
                    throw new IllegalArgumentException("motifscaff_spec token '${token}' names chain ${keep.group(1)}. Keep tokens must name the binder, which is chain ${BINDER_CHAIN}.")
                }
                int lo = keep.group(2).toInteger()
                int hi = (keep.group(3) ?: keep.group(2)).toInteger()
                if (hi < lo) {
                    throw new IllegalArgumentException("motifscaff_spec token '${token}' runs backwards.")
                }
                [lo, hi].each {
                    if (!position.containsKey(it)) {
                        throw new IllegalArgumentException("motifscaff_spec token '${token}': residue ${it} is not in chain ${BINDER_CHAIN} of input_pdb.")
                    }
                }
                def last = segments ? segments[-1] : null
                if (last && position[lo] <= position[last[1]]) {
                    throw new IllegalArgumentException("motifscaff_spec token '${token}' does not follow the previous keep token. PartialCraft keeps fixed segments in input order, without overlap.")
                }
                segments << [lo, hi, pending]
                pending = null
            } else {
                def insert = (token =~ /^(\d+)(?:-(\d+))?$/)
                if (!insert.matches()) {
                    throw new IllegalArgumentException("motifscaff_spec token '${token}' is neither a keep token ('${BINDER_CHAIN}10-50') nor an insert length ('5' or '7-10').")
                }
                if (pending != null) {
                    throw new IllegalArgumentException("motifscaff_spec has two insert tokens in a row ('${pending}', '${token}'). Combine them into one.")
                }
                if (insert.group(2) && insert.group(2).toInteger() < insert.group(1).toInteger()) {
                    throw new IllegalArgumentException("motifscaff_spec insert '${token}' runs backwards.")
                }
                pending = insert.group(2) ? token : insert.group(1).toInteger()
            }
        }
        if (!segments) {
            throw new IllegalArgumentException("motifscaff_spec must keep at least one residue range, e.g. '${BINDER_CHAIN}10-50'.")
        }

        def entries = segments.collect { it[2] != null ? it[2] : 0 } + [pending != null ? pending : 0]
        def inputLengths = []
        def previousEnd = -1
        segments.each { seg ->
            inputLengths << position[seg[0]] - previousEnd - 1
            previousEnd = position[seg[1]]
        }
        inputLengths << residues.size() - 1 - previousEnd

        def positions = segments.collect { it[0] == it[1] ? "${it[0]}" : "${it[0]}-${it[1]}" }.join(',')
        return [positions: positions, regionLengths: entries == inputLengths ? null : entries]
    }

    static Map resolveMotifscaffSpec(String spec, File pdbFile) {
        return resolveMotifscaffSpec(spec, Utils.getPdbChainResidueNumbers(pdbFile, BINDER_CHAIN))
    }

    void validateParams() {
        // Checked against the input structure here so the launch fails, not a task already holding a GPU.
        def pdbFile = params.input_pdb ? new File(params.input_pdb.toString()) : null
        if (pdbFile?.isFile()) {
            def chains = Utils.getPdbChainIds(pdbFile)
            if (!(BINDER_CHAIN in chains)) {
                throw new IllegalArgumentException("${params.design_mode} needs the existing binder as chain ${BINDER_CHAIN} of input_pdb. Chains found: ${chains.sort().join(', ')}.")
            }
            if (chains.size() < 2) {
                throw new IllegalArgumentException("input_pdb has only chain ${BINDER_CHAIN}. ${params.design_mode} needs at least one target chain besides the binder.")
            }
        }

        def pcMode = pcDesignMode(params.design_mode)

        // PartialCraft has no sequence-only or structure-free counterpart to these, so they would
        // be silently ignored.
        def unsupported = ['motifscaff_inpaint_seq', 'flexible_residues'].findAll { params[it] }
        if (unsupported) {
            throw new IllegalArgumentException("${unsupported.join(', ')} ${unsupported.size() == 1 ? 'is' : 'are'} not supported by ${params.design_mode}. PartialCraft holds the structure and sequence of the residues motifscaff_spec keeps, and rebuilds the rest.")
        }

        if (pcMode == 'partial') {
            if (!params.motifscaff_spec) {
                throw new IllegalArgumentException("motifscaff_spec is required for design_mode 'partialcraft_motifscaff': its keep tokens name the binder residues held at their input coordinates, e.g. '${BINDER_CHAIN}10-50'.")
            }
            if (!params.motifscaff_spec.toString().matches(/^(([A-Za-z]\d+(-\d+)?)|(\d+(-\d+)?))(,(([A-Za-z]\d+(-\d+)?)|(\d+(-\d+)?)))*$/)) {
                throw new IllegalArgumentException("motifscaff_spec format invalid. Must be an ordered list of chain-A keep tokens ('${BINDER_CHAIN}10-50') and/or bare insert counts ('5' or '7-10'). Got '${params.motifscaff_spec}'.")
            }
            if (pdbFile?.isFile()) {
                resolveMotifscaffSpec(params.motifscaff_spec.toString(), pdbFile)
            }
        } else {
            // PartialCraft reads these only on the partial-hallucination path and refuses them
            // elsewhere rather than ignoring them: an ignored key leaves the trajectory on the
            // defaults, which still completes and writes plausible results for a different
            // experiment. Caught here so the launch fails, not a task already holding a GPU.
            if (params.motifscaff_spec) {
                throw new IllegalArgumentException("motifscaff_spec is read only when design_mode is 'partialcraft_motifscaff', and design_mode is '${params.design_mode}'. Drop it, or switch to -profile partialcraft_motifscaff.")
            }
        }

        if (params.pc_loss_objective && !(params.pc_loss_objective in ['iptm', 'ipsae', 'actifptm'])) {
            throw new IllegalArgumentException("pc_loss_objective must be 'iptm', 'ipsae' or 'actifptm'. Got '${params.pc_loss_objective}'.")
        }

        def hotspot = params.hotspot_residues
        if (hotspot && !hotspot.matches(Utils.RESIDUE_SPEC_REGEX)) {
            throw new IllegalArgumentException("hotspot_residues format invalid. Acceptable: 'A10,A12-15,B' (chain identifier is required).")
        }

        if (params.pc_advanced_json && !new File(params.pc_advanced_json.toString()).exists()) {
            throw new FileNotFoundException("Advanced settings JSON file not found at path: ${params.pc_advanced_json}. Please ensure the file exists and the path is correct.")
        }
    }

    List<String> startupMessages() {
        def messages = ["Using PartialCraft in '${pcDesignMode(params.design_mode)}' mode with the following design parameters:"]
        messages << "* Existing binder chain = ${BINDER_CHAIN}, target chains = every other protein chain in input_pdb"
        if (params.motifscaff_spec) {
            messages << "* Motif scaffold spec = ${params.motifscaff_spec}"
        }
        if (params.hotspot_residues) {
            messages << "* Target hotspots = ${params.hotspot_residues}"
        }
        if (params.pc_loss_objective) {
            messages << "* Interface objective driven = ${params.pc_loss_objective}"
        }
        def held = (pcDesignMode(params.design_mode) == 'partial' ? ['motif'] : []) + (params.pc_fix_interface_residues ? ['interface residues'] : [])
        if (held) {
            messages << "* Held through downstream sequence design: ${held.join(' and ')}"
        }
        return messages
    }

    List<String> collectInputFiles() {
        def inputs = [params.input_pdb]
        if (params.pc_advanced_json) {
            inputs << params.pc_advanced_json
        }
        return inputs
    }

    // PartialCraft's own settings (from its settings_advanced/partial/): the gradient-based
    // 4-stage algorithm, used for both partial hallucination and binder redesign.
    String advancedSettingsRelativePath() {
        return 'partial_design_4stage_noMPNN.json'
    }
}
